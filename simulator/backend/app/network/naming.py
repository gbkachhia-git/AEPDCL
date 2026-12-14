"""Names of the synthetic organisation units, read from an editable JSON file (see names/README.md).

* default file (shipped in the image): ``app/network/names/msedcl_pune.json``
* override: env ``SIM_NAMES_FILE`` = path of another JSON file with the same schema
* lists are applied BY INDEX (position in the list = unit order); a list that is shorter than the number of units falls back to generic
  ``"<Label> <n>"`` names (``Zone 3``, ``Sub-division 9``, substations ``Locality 11``)
* an invalid / unreadable file never breaks generation: a warning is logged and the shipped default (or, as a last resort, the built-in
  generic set) is used
"""
from __future__ import annotations

import json
import logging
import os
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

log = logging.getLogger("sim.network.names")

ENV_VAR = "SIM_NAMES_FILE"
DEFAULT_NAMES_FILE = Path(__file__).resolve().parent / "names" / "msedcl_pune.json"
MAX_NAME_LEN = 80

# org-unit levels below the DISCOM, top-down (`substation` is an asset level, listed here because it is named from the same file)
LEVELS = ("region", "zone", "circle", "division", "subdivision", "substation")
LIST_KEYS = {"regions": "region", "zones": "zone", "circles": "circle", "divisions": "division", "subdivisions": "subdivision", "substations": "substation"}
DEFAULT_LEVEL_LABELS = {"region": "Region", "zone": "Zone", "circle": "Circle", "division": "Division", "subdivision": "Sub-division", "substation": "Substation"}
GENERIC_STEM = {**DEFAULT_LEVEL_LABELS, "substation": "Locality"}   # "SS11 Locality 11 33/11 kV S/S (synthetic)"
BUILTIN_DISCOM = "Demo DISCOM (synthetic)"
KNOWN_KEYS = {"discom", "level_labels", *LIST_KEYS}


class NamesFileError(ValueError):
    """The names file is invalid; ``problems`` lists every issue found."""

    def __init__(self, source: str, problems: list[str]):
        self.source, self.problems = source, problems
        super().__init__(f"invalid names file {source}: " + "; ".join(problems))


@dataclass(frozen=True)
class NameSet:
    discom: str = BUILTIN_DISCOM
    lists: dict[str, tuple[str, ...]] = field(default_factory=lambda: {lv: () for lv in LEVELS})
    level_labels: dict[str, str] = field(default_factory=lambda: dict(DEFAULT_LEVEL_LABELS))
    source: str = "built-in"

    def name(self, level: str, index: int) -> str:
        """Name of the unit with 0-based `index` at `level`; generic `<Label> <index+1>` when the list is too short."""
        lst = self.lists.get(level, ())
        if 0 <= index < len(lst):
            return lst[index]
        return f"{GENERIC_STEM[level] if level == 'substation' else self.level_labels.get(level, GENERIC_STEM[level])} {index + 1}"


def parse_names(doc: Any, source: str = "<memory>") -> NameSet:
    """Validate a parsed JSON document; raises NamesFileError listing every problem."""
    problems: list[str] = []
    if not isinstance(doc, dict):
        raise NamesFileError(source, [f"top level must be a JSON object, got {type(doc).__name__}"])
    discom = doc.get("discom", BUILTIN_DISCOM)
    if not isinstance(discom, str) or not discom.strip():
        problems.append("'discom' must be a non-empty string")
        discom = BUILTIN_DISCOM
    elif len(discom.strip()) > MAX_NAME_LEN:
        problems.append(f"'discom' is longer than {MAX_NAME_LEN} characters")
    lists: dict[str, tuple[str, ...]] = {}
    for key, level in LIST_KEYS.items():
        val = doc.get(key, [])
        if not isinstance(val, list):
            problems.append(f"'{key}' must be a list of strings, got {type(val).__name__}")
            lists[level] = ()
            continue
        items: list[str] = []
        for i, v in enumerate(val):
            if not isinstance(v, str) or not v.strip():
                problems.append(f"'{key}[{i}]' must be a non-empty string")
            elif len(v.strip()) > MAX_NAME_LEN:
                problems.append(f"'{key}[{i}]' is longer than {MAX_NAME_LEN} characters")
            else:
                items.append(v.strip())
        lists[level] = tuple(items)
    labels = dict(DEFAULT_LEVEL_LABELS)
    ll = doc.get("level_labels", {})
    if not isinstance(ll, dict):
        problems.append("'level_labels' must be an object")
    else:
        for k, v in ll.items():
            if k not in DEFAULT_LEVEL_LABELS:
                problems.append(f"'level_labels.{k}' is not a known level (expected one of {', '.join(DEFAULT_LEVEL_LABELS)})")
            elif not isinstance(v, str) or not v.strip():
                problems.append(f"'level_labels.{k}' must be a non-empty string")
            else:
                labels[k] = v.strip()
    unknown = [k for k in doc if k not in KNOWN_KEYS and not str(k).startswith("_")]
    if unknown:
        log.warning("names file %s: ignoring unknown key(s) %s", source, ", ".join(map(str, unknown)))
    if problems:
        raise NamesFileError(source, problems)
    return NameSet(discom=discom.strip(), lists=lists, level_labels=labels, source=source)


def read_names_file(path: str | os.PathLike) -> NameSet:
    p = Path(path)
    try:
        text = p.read_text(encoding="utf-8-sig")
    except OSError as e:
        raise NamesFileError(str(p), [f"cannot read file ({e.strerror or e})"]) from e
    try:
        doc = json.loads(text)
    except json.JSONDecodeError as e:
        raise NamesFileError(str(p), [f"not valid JSON: {e.msg} (line {e.lineno}, column {e.colno})"]) from e
    return parse_names(doc, str(p))


_CACHE: dict[tuple[str, int], NameSet] = {}


def _mtime(p: Path) -> int:
    try:
        return p.stat().st_mtime_ns
    except OSError:
        return -1


def resolve_path(path: str | os.PathLike | None = None) -> Path:
    return Path(path or os.environ.get(ENV_VAR) or DEFAULT_NAMES_FILE)


def load_names(path: str | os.PathLike | None = None) -> NameSet:
    """Names to use: explicit `path`, else env SIM_NAMES_FILE, else the shipped default. Invalid file -> warning + shipped default
    (-> built-in generic set if even that is unusable). Results are cached per (path, mtime) so edits are picked up on the next call."""
    p = resolve_path(path)
    key = (str(p), _mtime(p))
    hit = _CACHE.get(key)
    if hit is not None:
        return hit
    try:
        res = read_names_file(p)
    except NamesFileError as e:
        log.warning("%s - falling back to the shipped default names (%s)", e, DEFAULT_NAMES_FILE.name)
        if p.resolve() == DEFAULT_NAMES_FILE.resolve():
            res = NameSet()
        else:
            try:
                res = read_names_file(DEFAULT_NAMES_FILE)
            except NamesFileError as e2:
                log.warning("%s - using built-in generic names", e2)
                res = NameSet()
    if len(_CACHE) > 16:
        _CACHE.clear()
    _CACHE[key] = res
    return res
