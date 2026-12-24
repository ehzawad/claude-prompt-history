"""Steps for drive() that tests of detail.html share, and the page they look at."""
from __future__ import annotations

import json
from pathlib import Path

from chronicle import facts, page
from chronicle.model import Session
from tests.support.models import derive
from tests.support.sessions import Home

# Opens everything that can be opened, until nothing closed is left.
OPEN_ALL = """(async () => {
  for (;;) {
    document.querySelectorAll("details").forEach(one => { one.open = true; });
    document.querySelectorAll("button.more").forEach(one => one.click());
    const closed = [...document.querySelectorAll("main button[aria-expanded=false]")];
    closed.forEach(one => one.click());
    do await new Promise(later => setTimeout(later, 10)); while (document.querySelector("[aria-busy]"));
    if (!closed.length) return document.querySelectorAll("*").length;
  }
})()"""
STATUS = 'document.querySelector("[role=status]").textContent'


def write_page(home: Home, out: Path) -> tuple[Session, str]:
    """(session, address of its page) for the session written so far."""
    session = derive(home, out)
    page.write(session, facts.compute(session), "ab" * 32, out / "detail.html")
    return session, (out / "detail.html").as_uri()


def search(query: str, kind: str = "") -> list[dict]:
    """Steps that search and wait for the answer, which the last step gives."""
    chip = f"""[...document.querySelectorAll(".kinds button")].find(one => one.textContent === {json.dumps(kind)}).click()"""
    return [
        {"run": f"""(() => {{ document.querySelector("input[type=search]").value = {json.dumps(query)};
          {chip if kind else 'document.querySelector("form").requestSubmit()'} }})()"""},
        {"until": f"/result|Nothing/.test({STATUS})"}, {"run": STATUS}]


def shown(name: str, inside: str = "") -> str:
    """An expression that tells whether the place with this id is on the screen, marked, and holds a text."""
    return f"""(() => {{ const here = document.querySelector(".here"); if (!here) return false;
      const box = here.getBoundingClientRect(), bar = document.getElementById("tools").offsetHeight;
      return (here.id || here.dataset.id) === {json.dumps(name)} && box.bottom > bar && box.top < innerHeight
        && here.textContent.includes({json.dumps(inside)}) && !document.querySelector("[aria-busy]"); }})()"""
