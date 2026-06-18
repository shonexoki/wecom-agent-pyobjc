from __future__ import annotations

import re
from dataclasses import dataclass
from pathlib import Path

from wecom_agent.config import Settings
from wecom_agent.logging_utils import get_logger


@dataclass
class KnowledgeHit:
    path: str
    title: str
    score: int
    snippet: str
    matched_terms: list[str]


class KnowledgeBaseService:
    """A minimal local knowledge retrieval service.

    这层先不做向量库，也不引入额外基础设施。
    第一版目标只有两个：
    1. 允许把本地 Markdown / txt 文档作为知识源
    2. 给 Agent 提供稳定、可解释、可独立调试的检索结果

    之所以先做成轻量关键词检索，是为了把知识增强入口先接稳。
    后续如果需要再升级为 embedding / rerank，也只需要替换这里的实现。
    """

    SUPPORTED_SUFFIXES = {".md", ".markdown", ".txt"}

    def __init__(self, settings: Settings) -> None:
        self.settings = settings
        self.logger = get_logger("knowledge_base_service")

    def search(
        self,
        query: str,
        *,
        max_hits: int | None = None,
        snippet_max_chars: int | None = None,
    ) -> dict[str, object]:
        normalized_query = (query or "").strip()
        hits_limit = max(1, int(max_hits or self.settings.knowledge_max_hits))
        snippet_limit = max(80, int(snippet_max_chars or self.settings.knowledge_snippet_max_chars))
        base_dir = self.settings.knowledge_dir
        if not self.settings.knowledge_enabled:
            return {
                "enabled": False,
                "knowledge_dir": str(base_dir),
                "query": normalized_query,
                "hits": [],
                "reason": "knowledge disabled",
            }
        if not normalized_query:
            return {
                "enabled": True,
                "knowledge_dir": str(base_dir),
                "query": normalized_query,
                "hits": [],
                "reason": "empty query",
            }
        if not base_dir.exists():
            return {
                "enabled": True,
                "knowledge_dir": str(base_dir),
                "query": normalized_query,
                "hits": [],
                "reason": "knowledge dir not found",
            }

        terms = self._extract_terms(normalized_query)
        if not terms:
            return {
                "enabled": True,
                "knowledge_dir": str(base_dir),
                "query": normalized_query,
                "hits": [],
                "reason": "no searchable terms",
            }

        hits: list[KnowledgeHit] = []
        files_scanned = 0
        for path in self._iter_knowledge_files(base_dir):
            files_scanned += 1
            content = self._safe_read_text(path)
            if not content:
                continue
            hit = self._score_document(path, content, terms, snippet_limit)
            if hit is not None:
                hits.append(hit)

        hits.sort(key=lambda item: (-item.score, item.path))
        selected = hits[:hits_limit]
        self.logger.info(
            "knowledge search finished query=%s files_scanned=%d matched=%d returned=%d",
            normalized_query,
            files_scanned,
            len(hits),
            len(selected),
        )
        return {
            "enabled": True,
            "knowledge_dir": str(base_dir),
            "query": normalized_query,
            "files_scanned": files_scanned,
            "hits": [
                {
                    "path": item.path,
                    "title": item.title,
                    "score": item.score,
                    "snippet": item.snippet,
                    "matched_terms": item.matched_terms,
                }
                for item in selected
            ],
        }

    def list_documents(self) -> list[dict[str, str]]:
        base_dir = self.settings.knowledge_dir
        if not base_dir.exists():
            return []
        documents: list[dict[str, str]] = []
        for path in self._iter_knowledge_files(base_dir):
            relative = path.relative_to(base_dir).as_posix()
            documents.append(
                {
                    "path": relative,
                    "title": path.stem,
                }
            )
        return documents

    def _iter_knowledge_files(self, base_dir: Path):
        for path in sorted(base_dir.rglob("*")):
            if not path.is_file():
                continue
            if path.suffix.lower() not in self.SUPPORTED_SUFFIXES:
                continue
            yield path

    @staticmethod
    def _safe_read_text(path: Path) -> str:
        try:
            return path.read_text(encoding="utf-8").strip()
        except UnicodeDecodeError:
            return path.read_text(encoding="utf-8", errors="ignore").strip()

    @staticmethod
    def _extract_terms(query: str) -> list[str]:
        tokens = re.findall(r"[\u4e00-\u9fff]{2,}|[A-Za-z0-9._:/-]{2,}", query)
        deduped: list[str] = []
        for token in tokens:
            value = token.strip().lower()
            if value and value not in deduped:
                deduped.append(value)
        return deduped

    def _score_document(
        self,
        path: Path,
        content: str,
        terms: list[str],
        snippet_limit: int,
    ) -> KnowledgeHit | None:
        lowered = content.lower()
        matched_terms: list[str] = []
        score = 0
        first_index: int | None = None
        for term in terms:
            count = lowered.count(term)
            if count <= 0:
                continue
            matched_terms.append(term)
            score += count * max(2, min(len(term), 12))
            index = lowered.find(term)
            if index >= 0 and (first_index is None or index < first_index):
                first_index = index
        if not matched_terms:
            return None
        snippet = self._build_snippet(content, first_index or 0, snippet_limit)
        return KnowledgeHit(
            path=path.relative_to(self.settings.knowledge_dir).as_posix(),
            title=path.stem,
            score=score,
            snippet=snippet,
            matched_terms=matched_terms,
        )

    @staticmethod
    def _build_snippet(content: str, index: int, limit: int) -> str:
        compact = re.sub(r"\s+", " ", content).strip()
        if len(compact) <= limit:
            return compact
        start = max(0, min(len(compact), index) - (limit // 3))
        end = min(len(compact), start + limit)
        snippet = compact[start:end].strip()
        if start > 0:
            snippet = "..." + snippet
        if end < len(compact):
            snippet = snippet + "..."
        return snippet
