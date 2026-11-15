"""Requirement tracing: link business requirements, functional requirements and acceptance criteria to
plan, tasks, code, tests and documentation.

1. Explicit links: the requirement id is written in the artifact (e.g. a test docstring "AC-3").
2. Embedding links: semantic similarity between the requirement and an artifact unit
   (local hashing embeddings by default; sentence-transformers or pgvector are optional).
3. LLM confirmation: a small model confirms or rejects every embedding link (if an LLM is configured).
"""

from __future__ import annotations

import ast
import hashlib
import math
import re
from dataclasses import dataclass

from .bundle import REF_ID, Bundle, expand_ranges
from .config import settings
from .models import ArtifactType as A
from .models import Requirement, TraceLink

DIM = 512
STOP = set("""a an the of to for and or in on at by with is are be been being it its this that these those
must should shall may can will not no as from into than then when given which who whose there their our
your per each any all only also if else such system""".split())
EMBED_THRESHOLD = 0.30


@dataclass
class Unit:
    artifact: A
    location: str
    text: str


def _split_identifier(token: str) -> list[str]:
    token = re.sub(r"([a-z])([A-Z])", r"\1 \2", token)
    return [t for t in re.split(r"[_\W]+", token.lower()) if t]


def _stem(word: str) -> str:
    for suffix in ("ing", "ed", "es", "s"):
        if word.endswith(suffix) and len(word) - len(suffix) >= 4:
            return word[: -len(suffix)]
    return word


def tokens(text: str) -> list[str]:
    out = []
    for raw in re.findall(r"[A-Za-z][A-Za-z0-9_]*", REF_ID.sub(" ", text)):
        for t in _split_identifier(raw):
            if t not in STOP and len(t) > 1:
                out.append(_stem(t))
    return out


class HashingEmbedder:
    """Deterministic, dependency-free embedding: signed feature hashing of unigrams and bigrams."""

    def embed(self, text: str) -> list[float]:
        vec = [0.0] * DIM
        toks = tokens(text)
        feats = toks + [f"{a}_{b}" for a, b in zip(toks, toks[1:], strict=False)]
        for f in feats:
            h = int(hashlib.md5(f.encode()).hexdigest(), 16)
            vec[h % DIM] += 1.0 if (h >> 9) & 1 else -1.0
        norm = math.sqrt(sum(v * v for v in vec)) or 1.0
        return [v / norm for v in vec]


class SentenceTransformerEmbedder:  # pragma: no cover - optional dependency
    def __init__(self, model: str = "sentence-transformers/all-MiniLM-L6-v2"):
        from sentence_transformers import SentenceTransformer

        self.model = SentenceTransformer(model)

    def embed(self, text: str) -> list[float]:
        return list(map(float, self.model.encode(text, normalize_embeddings=True)))


_embedder = None


def embedder():
    global _embedder
    if _embedder is None:
        if settings.embeddings == "sentence-transformers":
            _embedder = SentenceTransformerEmbedder()
        else:
            _embedder = HashingEmbedder()
    return _embedder


def cosine(a: list[float], b: list[float]) -> float:
    return sum(x * y for x, y in zip(a, b, strict=False))


# --------------------------------------------------------------------------- units
def code_units(bundle: Bundle, tests: bool) -> list[Unit]:
    units = []
    for path in bundle.changed_files():
        if path not in bundle.repo_files or not path.endswith(".py"):
            continue
        if bundle.is_test_file(path) != tests or (not tests and not bundle.is_source_file(path)):
            continue
        text = bundle.repo_files[path]
        try:
            tree = ast.parse(text)
        except SyntaxError:
            continue
        changed = bundle.changed_lines(path)
        for node in ast.walk(tree):
            if isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef, ast.ClassDef)):
                if tests and not node.name.startswith("test"):
                    continue
                span = set(range(node.lineno, (node.end_lineno or node.lineno) + 1))
                if not tests and not span & changed:
                    continue
                if isinstance(node, ast.ClassDef):
                    # a class is represented by its name and docstring; its methods are separate units
                    body = f"class {node.name}: {ast.get_docstring(node) or ''}"
                else:
                    body = ast.get_source_segment(text, node) or node.name
                units.append(Unit(A.TESTS if tests else A.CODE, f"{path}:{node.lineno}:{node.name}", body))
    return units


def text_units(text: str, artifact: A, source: str) -> list[Unit]:
    units = []
    for i, line in enumerate(text.splitlines(), start=1):
        if len(line.strip()) > 8:
            units.append(Unit(artifact, f"{source}:{i}", line.strip()))
    return units


def doc_units(bundle: Bundle) -> list[Unit]:
    units = []
    for path, text in bundle.repo_files.items():
        if bundle.is_doc_file(path):
            units += text_units(text, A.DOCUMENTATION, path)
    return units


def all_units(bundle: Bundle) -> list[Unit]:
    return (
        text_units(bundle.texts.get("spec", ""), A.SPECIFICATION, "spec.md")
        + text_units(bundle.texts.get("plan", ""), A.PLAN, "plan.md")
        + text_units(bundle.texts.get("tasks", ""), A.TASKS, "tasks.md")
        + code_units(bundle, tests=False)
        + code_units(bundle, tests=True)
        + doc_units(bundle)
    )


# --------------------------------------------------------------------------- linking
def build_trace(bundle: Bundle, llm=None) -> list[TraceLink]:
    units = all_units(bundle)
    emb = embedder()
    vectors = [emb.embed(u.text) for u in units]
    links: list[TraceLink] = []
    reqs: list[Requirement] = bundle.requirements
    fr_refs = {r.id: r.refs for r in reqs if r.kind == "FR"}
    for req in reqs:
        explicit_seen: set[tuple[A, str]] = set()
        for u in units:
            if re.search(rf"\b{re.escape(req.id)}\b", expand_ranges(u.text)):
                if u.artifact == A.SPECIFICATION and req.source == "spec.md" and u.text.lstrip("-* ").startswith(("**" + req.id, req.id)):
                    continue  # the definition itself
                links.append(TraceLink(requirement_id=req.id, artifact=u.artifact, location=u.location, method="explicit"))
                explicit_seen.add((u.artifact, u.location))
        # BRs referenced by an FR "(BR-1, BR-2)" are carried into the specification
        if req.kind == "BR":
            for fr, refs in fr_refs.items():
                if req.id in refs:
                    links.append(TraceLink(requirement_id=req.id, artifact=A.SPECIFICATION, location=f"spec.md:{fr}",
                                           method="explicit"))
        qv = emb.embed(req.text)
        best: dict[A, list[tuple[float, Unit]]] = {}
        for u, v in zip(units, vectors, strict=False):
            if (u.artifact, u.location) in explicit_seen:
                continue
            if req.kind in ("FR", "AC") and u.artifact == A.SPECIFICATION:
                continue
            score = cosine(qv, v)
            if score >= EMBED_THRESHOLD:
                best.setdefault(u.artifact, []).append((score, u))
        for artifact, scored in best.items():
            for score, u in sorted(scored, key=lambda s: -s[0])[:3]:
                links.append(TraceLink(requirement_id=req.id, artifact=artifact, location=u.location,
                                       method="embedding", score=round(score, 3)))
    if llm is not None:
        links = _confirm_with_llm(bundle, links, units, llm)
    return links


def _confirm_with_llm(bundle: Bundle, links: list[TraceLink], units: list[Unit], llm) -> list[TraceLink]:
    by_loc = {(u.artifact, u.location): u for u in units}
    reqs = {r.id: r for r in bundle.requirements}
    candidates = [lk for lk in links if lk.method == "embedding" and lk.artifact in (A.CODE, A.TESTS)]
    if not candidates:
        return links
    items = []
    for i, lk in enumerate(candidates):
        unit = by_loc.get((lk.artifact, lk.location))
        if unit is None:
            continue
        items.append({"index": i, "requirement": f"{lk.requirement_id}: {reqs[lk.requirement_id].text}",
                      "artifact": lk.artifact.value, "content": unit.text[:1500]})
    verdicts = llm.confirm_links(items)
    for v in verdicts:
        idx = v.get("index")
        if isinstance(idx, int) and 0 <= idx < len(candidates):
            candidates[idx].confirmed = bool(v.get("related"))
            candidates[idx].method = "llm" if v.get("related") else "embedding"
    return links
