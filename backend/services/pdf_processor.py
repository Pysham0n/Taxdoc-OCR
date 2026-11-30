"""Bank statement table extraction."""
import asyncio
import io
import logging
import re
from typing import Awaitable, Callable, Optional

import pdf_inspector
from langchain_core.prompts import ChatPromptTemplate
from langchain_openrouter import ChatOpenRouter
from openpyxl import Workbook
from openpyxl.styles import Alignment, Font, PatternFill
from pydantic import BaseModel

from config import Settings
from services.ocr_processor import OCRProcessor

logger = logging.getLogger(__name__)

ProgressCallback = Callable[[int], Awaitable[None]]

SYSTEM_PROMPT = """Reconstruis les tableaux d'une page de relevé bancaire à partir de son Markdown extrait (colonnes possiblement décalées).
- Retourne chaque tableau de transactions ou de soldes: headers + rows, chaque row ayant autant de cellules que headers.
- Copie les valeurs telles quelles: ne calcule, ne traduis, ne reformate rien.
- Une description sur plusieurs lignes = une seule cellule.
- Ignore en-têtes, pieds de page, publicités et texte hors tableau.
- Aucun tableau: tables=[]."""

PROMPT = ChatPromptTemplate.from_messages(
    [("system", SYSTEM_PROMPT), ("human", "<document>\n{text}\n</document>")]
)

_SEPARATOR = re.compile(r"^\|?\s*:?-{3,}:?\s*(\|\s*:?-{3,}:?\s*)*\|?$")
_DATA_CELL = re.compile(r"^[-+(]?[$€]?\s?\d[\d\s.,]*\)?\s?\$?$|^\d{1,4}[-/.]\d{1,2}([-/.]\d{1,4})?$")
_NUMBER = re.compile(r"^-?\d+(\.\d+)?$")


class PDFValidationError(Exception):
    pass


class _Table(BaseModel):
    headers: list[str]
    rows: list[list[str]]


class _PageTables(BaseModel):
    tables: list[_Table]


# ---------------------------------------------------------------- markdown tables

def _split_row(line: str) -> list[str]:
    line = line.strip().removeprefix("|").removesuffix("|")
    return [c.strip().replace("\\|", "|") for c in re.split(r"(?<!\\)\|", line)]


def _fit_row(row: list[str], width: int, text_col: int) -> list[str]:
    """Fit a row to `width` cells. Overflow comes from unescaped '|' inside a
    cell, which is almost always the description, so fold it back there."""
    extra = len(row) - width
    if extra > 0:
        row = row[:text_col] + [" | ".join(row[text_col:text_col + extra + 1])] + row[text_col + extra + 1:]
    return row + [""] * (width - len(row))


def parse_markdown_tables(markdown: str) -> list[_Table]:
    tables, block = [], []
    for line in markdown.splitlines() + [""]:
        if line.strip().startswith("|"):
            block.append(line)
            continue
        if len(block) >= 2:
            rows = [_split_row(l) for l in block if not _SEPARATOR.match(l.strip())]
            headers, body = rows[0], rows[1:]
            width = len(headers)
            good = [r for r in body if len(r) == width] or [headers]
            # Description column = most non-numeric text in well-formed rows.
            text_col = max(range(width), key=lambda i: sum(len(r[i]) for r in good if not _DATA_CELL.match(r[i])))
            tables.append(_Table(headers=headers, rows=[_fit_row(r, width, text_col) for r in body]))
        block = []
    return tables


# ---------------------------------------------------------------- merging

def _norm(cells: list[str]) -> list[str]:
    return [" ".join(str(c).lower().split()) for c in cells]


def _looks_like_data(cells: list[str]) -> bool:
    return any(_DATA_CELL.match(c.strip()) for c in cells if c.strip())


def merge_continuations(tables: list[dict]) -> list[dict]:
    """Join a table with its continuation on the next page: same headers, or a
    headerless continuation (first row is data) with the same column count."""
    merged: list[dict] = []
    for t in tables:
        target = next(
            (
                m for m in reversed(merged)
                if m["pages_spanned"][-1] == t["page_num"] - 1
                and len(m["headers"]) == len(t["headers"])
                and (_norm(m["headers"]) == _norm(t["headers"]) or _looks_like_data(t["headers"]))
            ),
            None,
        )
        if target is None:
            merged.append({**t, "pages_spanned": [t["page_num"]]})
            continue
        rows = t["rows"] if _norm(target["headers"]) == _norm(t["headers"]) else [t["headers"], *t["rows"]]
        target["rows"] += [r for r in rows if _norm(r) != _norm(target["headers"])]
        target["pages_spanned"].append(t["page_num"])
    return merged


# ---------------------------------------------------------------- processor

class PDFProcessor:
    def __init__(self, ocr: OCRProcessor, llm: ChatOpenRouter, settings: Settings):
        self.ocr = ocr
        self.max_pages = settings.max_pdf_pages
        self.table_chain = (PROMPT | llm.with_structured_output(_PageTables, method="json_schema")).with_config(
            run_name="bank_statement_tables"
        )
        self._sem = asyncio.Semaphore(settings.llm_max_concurrency)

    def validate(self, pdf_bytes: bytes) -> int:
        """Return page count, or raise PDFValidationError."""
        if not pdf_bytes.startswith(b"%PDF"):
            raise PDFValidationError("Format PDF invalide")
        try:
            pages = pdf_inspector.classify_pdf_bytes(pdf_bytes).page_count
        except Exception as e:
            raise PDFValidationError(f"PDF illisible: {e}") from e
        if pages > self.max_pages:
            raise PDFValidationError(f"Le PDF a {pages} pages, maximum {self.max_pages}")
        return pages

    async def _page_markdown(self, pdf_bytes: bytes) -> dict[int, str]:
        """0-indexed page -> Markdown; OCR only the pages native extraction can't read."""
        result = await asyncio.to_thread(pdf_inspector.extract_pages_markdown_bytes, pdf_bytes)
        pages = {p.page: p.markdown for p in result.pages}
        need_ocr = [p.page for p in result.pages if p.needs_ocr]
        if need_ocr:
            logger.info("OCR for pages %s", [p + 1 for p in need_ocr])
            for page in await self.ocr.ocr_pdf(pdf_bytes, need_ocr):
                pages[page.index] = page.markdown
        return pages

    async def _ai_tables(self, markdown: str) -> list[_Table]:
        try:
            async with self._sem:
                return (await self.table_chain.ainvoke({"text": markdown})).tables
        except Exception as e:
            logger.warning("AI table extraction failed, using parsed tables: %s", e)
            return parse_markdown_tables(markdown)

    async def extract_tables_from_pdf(
        self, pdf_bytes: bytes, ai_mode: bool = False, progress_callback: Optional[ProgressCallback] = None
    ) -> list[dict]:
        async def progress(p: int):
            if progress_callback:
                await progress_callback(p)

        page_count = self.validate(pdf_bytes)
        pages = await self._page_markdown(pdf_bytes)
        await progress(40)

        per_page: dict[int, list[_Table]] = {}
        if ai_mode:
            async def run(idx: int, md: str):
                return idx, await self._ai_tables(md)

            jobs = [run(i, md) for i, md in pages.items() if md.strip()]
            for done, job in enumerate(asyncio.as_completed(jobs), 1):
                idx, found = await job
                per_page[idx] = found
                await progress(40 + int(done / len(jobs) * 45))
        else:
            per_page = {i: parse_markdown_tables(md) for i, md in pages.items()}

        tables = [
            {"page_num": idx + 1, "headers": t.headers, "rows": [_fit_row(r, len(t.headers), 0) for r in t.rows]}
            for idx in sorted(per_page)
            for t in per_page[idx]
            if t.headers and t.rows
        ]
        merged = merge_continuations(tables)
        logger.info("%d pages -> %d tables -> %d after merge", page_count, len(tables), len(merged))
        await progress(90)
        return merged

    @staticmethod
    def tables_to_excel(tables: list[dict]) -> bytes:
        wb = Workbook()
        if tables:
            wb.remove(wb.active)
        header_fill = PatternFill(start_color="CCCCCC", end_color="CCCCCC", fill_type="solid")

        for idx, table in enumerate(tables, 1):
            ws = wb.create_sheet(f"Table{idx}_P{'-'.join(map(str, table['pages_spanned']))}"[:31])
            ws.append(table["headers"])
            for cell in ws[1]:
                cell.font, cell.fill = Font(bold=True), header_fill
                cell.alignment = Alignment(horizontal="center", vertical="center")
            for row in table["rows"]:
                ws.append([float(v) if _NUMBER.match(v) else v for v in row])
            for col in ws.columns:
                width = max(len(str(c.value or "")) for c in col)
                ws.column_dimensions[col[0].column_letter].width = min(width + 2, 50)

        buf = io.BytesIO()
        wb.save(buf)
        return buf.getvalue()
