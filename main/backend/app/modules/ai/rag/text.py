"""Tokenisation, light stemming, domain synonyms and chunking shared by the KB and per-chat document search."""
from __future__ import annotations

import re
from dataclasses import dataclass

_WORD = re.compile(r"[a-z0-9]+")
STOP = frozenset(
    "a an and are as at be but by for from has have how i in is it its of on or that the their them then there these this to "
    "was were what when where which who whom why will with would you your can do does did should shall may might also into "
    "than about over under per via not no".split()
)

# acronym / synonym expansion applied to QUERIES (documents are indexed as written)
SYNONYMS: dict[str, list[str]] = {
    "dt": ["distribution", "transformer"],
    "dts": ["distribution", "transformer"],
    "ptr": ["power", "transformer"],
    "ptrs": ["power", "transformer"],
    "oltc": ["tap", "changer"],
    "cb": ["circuit", "breaker"],
    "pf": ["power", "factor"],
    "lt": ["low", "tension"],
    "ht": ["high", "tension"],
    "der": ["distributed", "energy", "resource"],
    "bess": ["battery", "storage"],
    "saifi": ["interruption", "frequency", "index"],
    "saidi": ["interruption", "duration", "index"],
    "atc": ["loss", "collection"],
    "overloaded": ["overload"],
    "overloading": ["overload"],
    "blackout": ["outage"],
    "interruption": ["outage"],
    "trip": ["outage", "breaker"],
    "restore": ["restoration"],
    "undervoltage": ["low", "voltage"],
    "overvoltage": ["high", "voltage"],
    "capacitor": ["capacitor", "reactive"],
    "ai": ["artificial", "intelligence", "autonomous"],
}


def stem(w: str) -> str:
    if len(w) > 4 and w.endswith("ies"):
        w = w[:-3] + "y"
    elif len(w) > 3 and w.endswith("s") and not w.endswith("ss"):
        w = w[:-1]
    if len(w) > 4 and w.endswith("e"):
        w = w[:-1]
    for suf in ("ing", "ed"):
        if w.endswith(suf) and len(w) - len(suf) >= 4:
            w = w[: -len(suf)]
            break
    return w


def tokenize(text: str, *, expand: bool = False) -> list[str]:
    out: list[str] = []
    for t in _WORD.findall(text.lower()):
        if expand and t in SYNONYMS:
            out.extend(stem(x) for x in SYNONYMS[t])
        if t in STOP:
            continue
        out.append(stem(t))
    return out


@dataclass
class Chunk:
    text: str
    section: str | None = None
    page: int | None = None


_HEAD = re.compile(r"^(#{1,4})\s+(.*\S)\s*$")


def _pack(paras: list[str], max_chars: int) -> list[str]:
    out: list[str] = []
    cur = ""
    for p in paras:
        p = p.strip()
        if not p:
            continue
        if len(p) > max_chars:  # very long paragraph → sentence windows
            if cur:
                out.append(cur)
                cur = ""
            sent = re.split(r"(?<=[.!?])\s+", p)
            buf = ""
            for s in sent:
                if len(buf) + len(s) + 1 > max_chars and buf:
                    out.append(buf.strip())
                    buf = ""
                buf += (" " if buf else "") + s
            if buf:
                out.append(buf.strip())
            continue
        if cur and len(cur) + len(p) + 2 > max_chars:
            out.append(cur)
            cur = p
        else:
            cur = f"{cur}\n\n{p}" if cur else p
    if cur:
        out.append(cur)
    return out


def chunk_markdown(text: str, title: str | None = None, max_chars: int = 900) -> list[Chunk]:
    """Heading-aware chunking: each chunk remembers its heading path (e.g. "Title > 3. Immediate actions")."""
    stack: list[tuple[int, str]] = []
    sections: list[tuple[str | None, list[str]]] = []
    cur_paras: list[str] = []
    cur_name: str | None = title
    buf: list[str] = []

    def flush_para() -> None:
        if buf:
            cur_paras.append("\n".join(buf))
            buf.clear()

    for line in text.splitlines():
        m = _HEAD.match(line)
        if m:
            flush_para()
            if cur_paras:
                sections.append((cur_name, list(cur_paras)))
                cur_paras.clear()
            lvl = len(m.group(1))
            while stack and stack[-1][0] >= lvl:
                stack.pop()
            stack.append((lvl, m.group(2)))
            names = [n for _, n in stack]
            cur_name = " > ".join(names) if (title is None or names[0] == title) else f"{title} > " + " > ".join(names)
        elif not line.strip():
            flush_para()
        else:
            buf.append(line.rstrip())
    flush_para()
    if cur_paras:
        sections.append((cur_name, list(cur_paras)))
    chunks: list[Chunk] = []
    for name, paras in sections:
        for piece in _pack(paras, max_chars):
            chunks.append(Chunk(text=piece, section=name))
    return chunks


def chunk_plain(text: str, page: int | None = None, section: str | None = None, max_chars: int = 900) -> list[Chunk]:
    paras = re.split(r"\n\s*\n", text)
    return [Chunk(text=p, section=section, page=page) for p in _pack(paras, max_chars)]


def snippet(text: str, query_tokens: set[str], width: int = 260) -> str:
    """Window of the chunk around the first query-term hit (for citations / highlighted results)."""
    flat = re.sub(r"\s+", " ", text).strip()
    if len(flat) <= width:
        return flat
    low = flat.lower()
    pos = -1
    for m in _WORD.finditer(low):
        if stem(m.group(0)) in query_tokens:
            pos = m.start()
            break
    start = max(0, (pos if pos >= 0 else 0) - width // 4)
    end = min(len(flat), start + width)
    s = flat[start:end].strip()
    return ("…" if start > 0 else "") + s + ("…" if end < len(flat) else "")
