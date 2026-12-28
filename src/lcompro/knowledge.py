"""지식 — 저장소의 마크다운(런북 · 처리 규칙). `index.md` 를 읽고 낱말로 찾는다(index.md → grep).

`index.md` 의 한 줄: `- [제목](경로) — 낱말: a, b, c`
런북의 `## 확인 순서` 아래 목록이 분석 리포트에 그대로 실린다.
"""
from __future__ import annotations

import re
from pathlib import Path

DEFAULT_ROOT = Path(__file__).parent / "knowledge"
LINE = re.compile(r"^- \[(?P<title>[^\]]+)\]\((?P<path>[^)]+)\)\s+—\s+낱말:\s*(?P<words>.+)$")
STEPS_HEADING = "## 확인 순서"


class KnowledgeError(Exception):
    pass


class Knowledge:
    def __init__(self, root: Path | str = DEFAULT_ROOT):
        self.root = Path(root)

    def docs(self) -> list[dict]:
        index = self.root / "index.md"
        try:
            lines = index.read_text(encoding="utf-8").splitlines()
        except OSError as exc:
            raise KnowledgeError(f"지식 폴더를 읽지 못했다 ({type(exc).__name__})") from exc
        found = []
        for line in lines:
            m = LINE.match(line.strip())
            if m:
                found.append({"title": m["title"], "path": m["path"],
                              "words": [w.strip().lower() for w in m["words"].split(",") if w.strip()]})
        return found

    def steps(self, path: str) -> list[str]:
        target = (self.root / path).resolve()
        if self.root.resolve() not in target.parents:
            raise KnowledgeError("지식 폴더 밖의 경로")
        try:
            lines = target.read_text(encoding="utf-8").splitlines()
        except OSError as exc:
            raise KnowledgeError(f"런북을 읽지 못했다: {path} ({type(exc).__name__})") from exc
        steps, inside = [], False
        for line in lines:
            if line.startswith("## "):
                inside = line.strip() == STEPS_HEADING
            elif inside and line.startswith("- "):
                steps.append(line[2:].strip())
        return steps

    def search(self, text: str) -> list[dict]:
        """낱말이 문장에 든 문서 — `{title, path, matched, steps}`."""
        text = text.lower()
        hits = []
        for doc in self.docs():
            matched = [w for w in doc["words"] if w in text]
            if matched:
                hits.append({"title": doc["title"], "path": doc["path"], "matched": matched,
                             "steps": self.steps(doc["path"])})
        return hits
