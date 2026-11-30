import asyncio
import io
import json
import logging
import os
import time
import uuid
from contextlib import asynccontextmanager
from typing import AsyncIterator, Optional

from fastapi import Depends, FastAPI, File, Form, HTTPException, Request, UploadFile
from fastapi.middleware.cors import CORSMiddleware
from fastapi.responses import JSONResponse, StreamingResponse
from langsmith import traceable
from PIL import Image
from pydantic import BaseModel, Field
from slowapi import _rate_limit_exceeded_handler
from slowapi.errors import RateLimitExceeded
from slowapi.middleware import SlowAPIMiddleware

from config import Settings
from services.llm_extractor import INVOICE_FIELDS, InvoiceField, LLMExtractor, build_chat_model
from services.ocr_processor import OCRProcessor
from services.pdf_processor import PDFProcessor, PDFValidationError
from utils.auth import auth_router, get_current_user, limiter
from utils.db import DatabaseConfig, DatabaseManager
from utils.helpers import save_document

logging.basicConfig(
    level=os.getenv("LOG_LEVEL", "INFO").upper(),
    format="%(asctime)s - %(name)s - %(levelname)s - %(message)s",
    handlers=[logging.StreamHandler(), logging.FileHandler("app.log")],
)
logger = logging.getLogger(__name__)

VERSION = "3.0.0"
IMAGE_EXTS = (".png", ".jpg", ".jpeg")
EXCEL_EXTS = (".xlsx", ".xls")
MAX_FILE_SIZE = 15 * 1024 * 1024
MAX_INVOICE_FILES = 50
CACHE_TTL = 3600
SSE_HEADERS = {"Cache-Control": "no-cache", "X-Accel-Buffering": "no", "Connection": "keep-alive"}

tables_cache: dict[str, dict] = {}


class InvoiceData(BaseModel):
    fournisseur: InvoiceField
    date_facture: InvoiceField
    numero_facture: InvoiceField
    sous_total: InvoiceField
    tps: InvoiceField
    tvq: InvoiceField
    total: InvoiceField
    devise: InvoiceField
    categorie_comptable: InvoiceField
    methode_de_payement: InvoiceField
    dernier_4_chif_num_carte: InvoiceField


class SaveInvoicesRequest(BaseModel):
    invoices: list[InvoiceData] = Field(..., min_length=1, max_length=100)


@asynccontextmanager
async def lifespan(app: FastAPI):
    settings = Settings()
    app.state.db = DatabaseManager(DatabaseConfig())
    await app.state.db.initialize()

    llm = build_chat_model(settings)
    app.state.ocr = OCRProcessor(settings)
    app.state.extractor = LLMExtractor(llm, settings)
    app.state.pdf = PDFProcessor(app.state.ocr, llm, settings)
    logger.info("Ready: LLM=%s OCR=%s", settings.llm_model, settings.ocr_model)

    yield
    await app.state.db.close()


app = FastAPI(title="Taxdoc OCR API", version=VERSION, lifespan=lifespan)
app.state.limiter = limiter
app.add_exception_handler(RateLimitExceeded, _rate_limit_exceeded_handler)
app.add_middleware(SlowAPIMiddleware)
app.add_middleware(
    CORSMiddleware,
    allow_origins=os.getenv("CORS_ORIGINS", "http://localhost:8080").split(","),
    allow_credentials=True,
    allow_methods=["GET", "POST", "PUT", "DELETE", "OPTIONS"],
    allow_headers=["*"],
    expose_headers=["*"],
    max_age=3600,
)
app.include_router(auth_router)


# ---------------------------------------------------------------- helpers ---------------------------------------

def sse(**payload) -> str:
    return f"data: {json.dumps(payload)}\n\n"


def has_ext(filename: Optional[str], exts: tuple[str, ...]) -> bool:
    return (filename or "").lower().endswith(exts)


def validate_size(data: bytes) -> None:
    if not data:
        raise HTTPException(400, "Fichier vide")
    if len(data) > MAX_FILE_SIZE:
        raise HTTPException(413, f"Fichier trop volumineux. Taille maximale: {MAX_FILE_SIZE // 2**20}MB")


def purge_cache() -> None:
    now = time.monotonic()
    for key in [k for k, v in tables_cache.items() if now - v["timestamp"] > CACHE_TTL]:
        tables_cache.pop(key, None)


# ---------------------------------------------------------------- invoices

@traceable(name="invoice_pipeline", process_inputs=lambda i: {"page_number": i.get("page_number")})
async def process_invoice(app_state, image: Image.Image, page_number: int) -> dict:
    page = await app_state.ocr.ocr_image(image)
    fields = await app_state.extractor.extract_invoice_data(page.markdown, page.confidence)
    return {k: fields[k].model_dump() for k in INVOICE_FIELDS}


async def invoices_stream(app_state, images: list[Image.Image]) -> AsyncIterator[str]:
    total = len(images)

    async def run(idx: int, img: Image.Image):
        try:
            return idx, await process_invoice(app_state, img, page_number=idx + 1)
        except Exception as e:
            logger.error("Page %d failed: %s", idx + 1, e)
            return idx, None

    results: dict[int, dict] = {}
    try:
        for done, job in enumerate(asyncio.as_completed([run(i, img) for i, img in enumerate(images)]), 1):
            idx, data = await job
            if data is not None:
                results[idx] = data
            yield sse(status="processing", message=f"Traitement page {done}/{total}",
                      progress=int(done / total * 100), current_page=done, total_pages=total)

        yield sse(status="completed", message=f"Extraction terminée: {len(results)}/{total} réussies",
                  progress=100, current_page=total, total_pages=total,
                  data=[results[i] for i in sorted(results)])
    except Exception as e:
        logger.exception("Invoice stream failed")
        yield sse(status="error", message="Erreur lors du traitement", progress=0, error=str(e))


@app.get("/")
async def root():
    return {"message": "Taxdoc OCR API", "version": VERSION, "status": "operational"}


@app.post("/api/analyze-invoices")
@limiter.limit("3/minute")
async def analyze_invoices(
    request: Request, files: list[UploadFile] = File(...), user: dict = Depends(get_current_user)
):
    if not files:
        raise HTTPException(400, "Aucun fichier fourni")
    if len(files) > MAX_INVOICE_FILES:
        raise HTTPException(400, f"Maximum {MAX_INVOICE_FILES} fichiers autorisés")

    images = []
    for n, file in enumerate(files, 1):
        if not has_ext(file.filename, IMAGE_EXTS):
            raise HTTPException(400, f"Fichier {n} ({file.filename}): format non supporté. Utilisez PNG, JPG ou JPEG")
        data = await file.read()
        validate_size(data)
        try:
            img = Image.open(io.BytesIO(data))
            img.load()
        except Exception as e:
            raise HTTPException(400, f"Fichier {n} ({file.filename}): impossible d'ouvrir l'image - {e}")
        images.append(img)

    logger.info("Processing %d invoice images", len(images))
    return StreamingResponse(invoices_stream(request.app.state, images),
                             media_type="text/event-stream", headers=SSE_HEADERS)


# ---------------------------------------------------------------- bank statements -------------------------------------

@app.post("/api/analyze-bank-statement")
@limiter.limit("3/minute")
async def analyze_bank_statement(
    request: Request,
    file: UploadFile = File(...),
    ai_mode: bool = Form(True),
    user: dict = Depends(get_current_user),
):
    pdf: PDFProcessor = request.app.state.pdf

    async def generate():
        if not has_ext(file.filename, (".pdf",)):
            yield sse(status="error", error="Les relevés bancaires doivent être au format PDF uniquement")
            return
        try:
            data = await file.read()
            validate_size(data)
            pdf.validate(data)
        except HTTPException as e:
            yield sse(status="error", error=e.detail)
            return
        except PDFValidationError as e:
            yield sse(status="error", error=str(e))
            return

        yield sse(status="processing", progress=10, message="Validation du fichier...")

        queue: asyncio.Queue[int] = asyncio.Queue()
        task = asyncio.create_task(pdf.extract_tables_from_pdf(data, ai_mode=ai_mode, progress_callback=queue.put))
        while not task.done() or not queue.empty():
            try:
                progress = await asyncio.wait_for(queue.get(), timeout=0.5)
                yield sse(status="processing", progress=progress, message="Extraction des tableaux...")
            except asyncio.TimeoutError:
                pass

        try:
            tables = task.result()
        except Exception as e:
            logger.exception("Bank statement extraction failed")
            yield sse(status="error", error=f"Erreur extraction: {e}")
            return

        purge_cache()
        cache_id = str(uuid.uuid4())
        tables_cache[cache_id] = {"tables": tables, "owner": user["email"], "timestamp": time.monotonic()}
        logger.info("Bank statement processed: %d tables", len(tables))
        yield sse(status="completed", progress=100, data={"cache_id": cache_id, "table_count": len(tables)})

    return StreamingResponse(generate(), media_type="text/event-stream", headers=SSE_HEADERS)


@app.post("/api/download-excel")
@limiter.limit("30/minute")
async def download_excel(request: Request, cache_id: str = Form(...), user: dict = Depends(get_current_user)):
    purge_cache()
    cached = tables_cache.get(cache_id)
    if not cached or cached["owner"] != user["email"]:
        raise HTTPException(404, "Cache ID introuvable ou expiré")
    del tables_cache[cache_id]
    excel = await asyncio.to_thread(PDFProcessor.tables_to_excel, cached["tables"])
    return StreamingResponse(
        io.BytesIO(excel),
        media_type="application/vnd.openxmlformats-officedocument.spreadsheetml.sheet",
        headers={"Content-Disposition": "attachment; filename=bank_statement.xlsx"},
    )


# ---------------------------------------------------------------- persistence

@app.post("/api/save-invoices")
@limiter.limit("10/minute")
async def save_invoices(request: Request, body: SaveInvoicesRequest, user: dict = Depends(get_current_user)):
    ids = await request.app.state.db.insert_invoices_batch(body.invoices, user["email"])
    return {
        "message": f"{len(ids)} facture(s) enregistrée(s) avec succès",
        "invoice_ids": ids,
        "count": len(ids),
        "client_email": user["email"],
    }


@app.post("/api/save-bank-statement")
@limiter.limit("10/minute")
async def save_bank_statement(
    request: Request,
    file: UploadFile = File(...),
    bank_name: str = Form(...),
    user: dict = Depends(get_current_user),
):
    if not has_ext(file.filename, EXCEL_EXTS):
        raise HTTPException(400, "Le fichier doit être au format Excel (.xlsx ou .xls)")
    bank_name = bank_name.strip()
    if not bank_name:
        raise HTTPException(400, "Le nom de la banque est requis")
    data = await file.read()
    validate_size(data)

    try:
        result = await save_document(bank_name=bank_name, user_email=user["email"],
                                     file_bytes=data, file_name=file.filename)
    except Exception as e:
        logger.exception("Google Drive upload failed")
        raise HTTPException(500, f"Erreur lors de l'enregistrement du relevé bancaire: {e}")

    return {
        "message": "Relevé bancaire enregistré avec succès",
        "file_name": file.filename,
        "bank_name": bank_name,
        "user_email": user["email"],
        "drive_file_id": result["file_id"],
        "folder_structure": {k: result[k] for k in ("root_folder_id", "bank_folder_id", "user_folder_id")},
    }


@app.get("/health")
async def health(request: Request):
    db_ok = await request.app.state.db.health_check()
    status = "healthy" if db_ok else "degraded"
    return JSONResponse(
        status_code=200 if db_ok else 503,
        content={"status": status, "version": VERSION, "database": "connected" if db_ok else "unhealthy",
                 "cache_entries": len(tables_cache)},
    )


if __name__ == "__main__":
    import uvicorn

    uvicorn.run(app, host=os.getenv("HOST", "0.0.0.0"), port=int(os.getenv("PORT", "8000")))
