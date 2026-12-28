from __future__ import annotations

import re

from ..core import schema
from ..core.canonical import loads_strict
from ..core.errors import Invalid
from ..rules import model
from .staging import Staged


def parse(data: bytes, staged: Staged) -> None:
    document = schema.check(loads_strict(data), "requirement.v1", "requirement document")
    pointer = ""
    if isinstance(document, dict) and "requirements" in document:
        items, pointer = document["requirements"], "/requirements"
    elif isinstance(document, list):
        items = document
    else:
        items = [document]
    lines = _id_lines(data)
    seen: set[str] = set()
    for index, raw in enumerate(items):
        for _ in range(max(1, sum(len(c.get("rows", [])) for c in raw["criteria"]))):
            staged.count_row()
        if raw["id"] in seen:
            raise Invalid("DUPLICATE_ID", f"The document repeats the requirement ID {raw['id']}.", "Give each requirement its own ID.")
        seen.add(raw["id"])
        where = {"pointer": pointer if isinstance(document, dict) and not pointer else f"{pointer}/{index}"}
        # Only claim a line when the ID appears exactly once. Otherwise the pointer is the location.
        if len(lines.get(raw["id"], [])) == 1:
            where["line"] = lines[raw["id"]][0]
        requirement = model.normalize_requirement(raw, [where])
        for c, criterion in enumerate(requirement["criteria"]):
            for r, row in enumerate(criterion.get("rows", [])):
                row["source"] = [{"pointer": f"{where['pointer']}/criteria/{c}/rows/{r}"}]
        staged.requirements.append(requirement)
        staged.accepted += 1


def _id_lines(data: bytes) -> dict[str, list[int]]:
    found: dict[str, list[int]] = {}
    for number, line in enumerate(data.decode("utf-8-sig").splitlines(), 1):
        for match in re.finditer(r'"id"\s*:\s*"([^"\\]+)"', line):
            found.setdefault(match.group(1), []).append(number)
    return found
