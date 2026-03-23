from fastapi import FastAPI, UploadFile, File, Form, HTTPException, Request, Depends
from fastapi.middleware.cors import CORSMiddleware
from fastapi.responses import StreamingResponse, JSONResponse
from contextlib import asynccontextmanager
from slowapi import Limiter, _rate_limit_exceeded_handler
from slowapi.util import get_remote_address
from slowapi.errors import RateLimitExceeded
from slowapi.middleware import SlowAPIMiddleware
import io
import logging
from pydantic import BaseModel, Field
from typing import AsyncGenerator, Literal, Optional, Dict, List
import json
import asyncio
import uuid
from PIL import Image
import os
from dotenv import load_dotenv

from services.pdf_processor import PDFProcessor
from services.ocr_processor import OCRProcessor
from services.llm_extractor import LLMExtractor, InvoiceField
from utils.database_manger import DatabaseConfig, DatabaseManager
from utils.auth import auth_router, get_current_user
from utils.helpers import save_document 


# Load environment variables
load_dotenv()

# Configure logging
logging.basicConfig(
    level=logging.INFO,
    format='%(asctime)s - %(name)s - %(levelname)s - %(message)s',
    handlers=[
        logging.StreamHandler(),
        logging.FileHandler('app.log')
    ]
)
logger = logging.getLogger(__name__)

# Rate limiting configuration
limiter = Limiter(
    key_func=get_remote_address,
    default_limits=["100/hour"],
    strategy="fixed-window"
)


class InvoiceData(BaseModel):
    """Invoice data model for database insertion with validation"""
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
    """Request model for saving invoices"""
    invoices: List[InvoiceData] = Field(..., min_items=1, max_items=100)


class ProcessingStatus(BaseModel):
    """Real-time processing status"""
    status: Literal["processing", "completed", "error"]
    message: str
    progress: int = Field(..., ge=0, le=100)
    current_page: int = 0
    total_pages: int = 0
    data: Optional[List[Dict]] = None
    cache_id: Optional[str] = None
    error: Optional[str] = None


# In-memory cache for extracted tables per user
tables_cache: Dict[str, Dict] = {}

# Constants
SUPPORTED_INVOICE_FORMATS = {'.pdf', '.png', '.jpg', '.jpeg'}
SUPPORTED_BANK_FORMATS = {'.pdf'}
SUPPORTED_EXCEL_FORMATS = {'.xlsx', '.xls'}
MAX_FILE_SIZE = 15 * 1024 * 1024  # 15MB
CACHE_TTL = 3600  # 1 hour
BATCH_SIZE = 10  # Process 10 documents at a time
DELAY_BETWEEN_BATCHES = 2  # 2 seconds delay between batches to avoid rate limiting


@asynccontextmanager
async def lifespan(app: FastAPI):
    """Application lifespan manager for startup and shutdown events"""
    logger.info("Starting application...")
    
    # Initialize database
    try:
        db_config = DatabaseConfig()
        db_manager = DatabaseManager(db_config)
        await db_manager.initialize()
        app.state.db = db_manager
        logger.info("Database initialized successfully")
    except Exception as e:
        logger.error(f"Failed to initialize database: {e}")
        raise
    
    # Initialize services
    try:
        api_key = os.getenv('GEMINI_API_KEY')
        if not api_key:
            raise ValueError("GEMINI_API_KEY environment variable not set")
        
        app.state.pdf_processor = PDFProcessor(gemini_api_key=api_key)
        app.state.ocr_processor = OCRProcessor(gemini_api_key=api_key)
        app.state.llm_extractor = LLMExtractor(gemini_api_key=api_key)
        logger.info("Services initialized successfully")
    except Exception as e:
        logger.error(f"Failed to initialize services: {e}")
        raise
    
    yield
    
    # Cleanup on shutdown
    logger.info("Shutting down application...")
    if hasattr(app.state, 'db'):
        await app.state.db.close()
    logger.info("Application shutdown complete")


# Initialize FastAPI app
app = FastAPI(
    title="Invoice Analyzer API",
    version="2.0.0",
    description="Invoice and bank statement processing API",
    lifespan=lifespan
)

# Add rate limiting middleware
app.state.limiter = limiter
app.add_exception_handler(RateLimitExceeded, _rate_limit_exceeded_handler)
app.add_middleware(SlowAPIMiddleware)

# CORS middleware
app.add_middleware(
    CORSMiddleware,
    allow_origins=[
        "http://localhost:8080",
    ],
    allow_credentials=True,
    allow_methods=["GET", "POST", "PUT", "DELETE", "OPTIONS"],
    allow_headers=["*"],
    expose_headers=["*"],
    max_age=3600,
)

# Include authentication router
app.include_router(auth_router)

def is_image_file(filename: str) -> bool:
    """Check if file is an image (PNG, JPEG)"""
    return filename.lower().endswith(('.png', '.jpg', '.jpeg'))


def is_pdf_file(filename: str) -> bool:
    """Check if file is a PDF"""
    return filename.lower().endswith('.pdf')


def is_excel_file(filename: str) -> bool:
    """Check if file is an Excel file"""
    return filename.lower().endswith(('.xlsx', '.xls'))


def validate_file_size(file_bytes: bytes) -> None:
    """Validate file size"""
    if len(file_bytes) == 0:
        raise HTTPException(status_code=400, detail="Fichier vide")
    if len(file_bytes) > MAX_FILE_SIZE:
        raise HTTPException(
            status_code=413,
            detail=f"Fichier trop volumineux. Taille maximale: {MAX_FILE_SIZE // (1024*1024)}MB"
        )


async def process_single_invoice(
    image: Image.Image,
    page_number: int,
    ocr_processor: OCRProcessor,
    llm_extractor: LLMExtractor
) -> Dict:
    """
    Process a single invoice image: OCR + LLM extraction
    """
    try:
        # Extract text from single image
        extracted_text = await ocr_processor.extract_text_from_image(image)
        
        # Extract invoice data from text
        invoice_data = await llm_extractor.extract_invoice_data(extracted_text)
        
        return {
            'page_number': page_number,
            'data': invoice_data,
            'success': True
        }
    except Exception as e:
        logger.error(f"Error processing page {page_number}: {e}")
        return {
            'page_number': page_number,
            'error': str(e),
            'success': False
        }


async def process_invoices_stream(
    images: List[Image.Image],
    ocr_processor: OCRProcessor,
    llm_extractor: LLMExtractor
) -> AsyncGenerator[str, None]:
    """
    Stream processing status updates for multiple invoice images
    Process images in batches of 10 with delay between batches
    Real-time progress updates while maintaining correct order
    """
    try:
        total_pages = len(images)
        all_results = []
        
        # Process images in batches
        for batch_start in range(0, total_pages, BATCH_SIZE):
            batch_end = min(batch_start + BATCH_SIZE, total_pages)
            batch_images = images[batch_start:batch_end]
            
            # Create tasks with index tracking for correct ordering
            indexed_tasks = []
            for idx, img in enumerate(batch_images):
                page_num = batch_start + idx + 1
                task = process_single_invoice(
                    image=img,
                    page_number=page_num,
                    ocr_processor=ocr_processor,
                    llm_extractor=llm_extractor
                )
                indexed_tasks.append((page_num, task))
            
            # Process batch and collect results with their indices
            batch_results = []
            completed_count = 0
            
            # as_completed returns results as they finish
            for coro in asyncio.as_completed([t[1] for t in indexed_tasks]):
                try:
                    result = await coro
                    
                    if isinstance(result, Exception):
                        logger.error(f"Task processing error: {result}")
                        continue
                    
                    # Store result with page number for sorting later
                    page_num = result.get('page_number', 0)
                    batch_results.append((page_num, result))
                    completed_count += 1
                    
                    # Send real-time progress update
                    total_processed = len(all_results) + completed_count
                    progress = int((total_processed / total_pages) * 100)
                    
                    status_update = {
                        'status': 'processing',
                        'message': f'Traitement page {total_processed}/{total_pages}',
                        'progress': progress,
                        'current_page': total_processed,
                        'total_pages': total_pages
                    }
                    yield f"data: {json.dumps(status_update)}\n\n"
                    
                except Exception as e:
                    logger.error(f"Error processing invoice: {e}")
                    continue
            
            # Sort batch results by page number to maintain order
            batch_results.sort(key=lambda x: x[0])
            
            # Add sorted results to all_results
            for page_num, result in batch_results:
                all_results.append(result)
            
            # Add delay between batches to avoid rate limiting
            if batch_end < total_pages:
                await asyncio.sleep(DELAY_BETWEEN_BATCHES)
        
        # Filter successful results
        successful_results = [r for r in all_results if r.get('success')]
        failed_results = [r for r in all_results if not r.get('success')]
        
        if failed_results:
            logger.warning(f"Failed to process {len(failed_results)} pages")
        
        # Extract data from successful results
        extracted_data = []
        for r in successful_results:
            invoice_dict = {}
            for key, field in r['data'].items():
                # Convert InvoiceField to dict
                invoice_dict[key] = field.dict() if hasattr(field, 'dict') else {'value': str(field), 'confidence': 0.0}
            extracted_data.append(invoice_dict)

        # Send completion status
        result = {
            'status': 'completed',
            'message': f'Extraction terminée: {len(successful_results)}/{total_pages} réussies',
            'progress': 100,
            'current_page': total_pages,
            'total_pages': total_pages,
            'data': extracted_data
        }

        logger.info("Successfully completed processing all invoices")

        yield f"data: {json.dumps(result)}\n\n"
        
    except Exception as e:
        logger.error(f"Error in invoice processing stream: {e}", exc_info=True)
        error_result = {
            'status': 'error',
            'message': 'Erreur lors du traitement',
            'progress': 0,
            'error': str(e)
        }
        yield f"data: {json.dumps(error_result)}\n\n"

async def cleanup_expired_cache():
    """Remove expired cache entries"""
    current_time = asyncio.get_event_loop().time()
    expired_keys = [
        key for key, value in tables_cache.items()
        if current_time - value.get('timestamp', 0) > CACHE_TTL
    ]
    for key in expired_keys:
        tables_cache.pop(key, None)
    if expired_keys:
        logger.info(f"Cleaned up {len(expired_keys)} expired cache entries")


@app.get("/")
async def root():
    """Root endpoint with API information"""
    return {
        "message": "Invoice Analyzer API",
        "version": "2.0.0",
        "status": "operational",
        "supported_formats": {
            "invoices": list(SUPPORTED_INVOICE_FORMATS),
            "bank_statements": list(SUPPORTED_BANK_FORMATS)        
            },
    }


@app.post("/api/analyze-invoices")
@limiter.limit("3/minute")
async def analyze_invoices(
    request: Request,
    files: List[UploadFile] = File(...)
):
    """
    Analyze multiple invoice images and return extracted data via SSE
    Processes images in batches of 10 with rate limiting protection
    
    Rate limit: 3 requests per minute per IP
    """
    try:
        # Validate number of files
        if not files or len(files) == 0:
            raise HTTPException(status_code=400, detail="Aucun fichier fourni")
        
        if len(files) > 50:
            raise HTTPException(status_code=400, detail="Maximum 50 fichiers autorisés")
        
        images = []
        
        # Load and validate all images
        for idx, file in enumerate(files):
            filename = file.filename.lower() if file.filename else ""
            
            # Validate file type
            if not is_image_file(filename):
                raise HTTPException(
                    status_code=400,
                    detail=f"Fichier {idx + 1} ({file.filename}): Format non supporté. Utilisez PNG, JPG ou JPEG"
                )
            
            # Read and validate file
            file_bytes = await file.read()
            validate_file_size(file_bytes)
            
            # Convert to PIL Image
            try:
                image = Image.open(io.BytesIO(file_bytes))
                images.append(image)
            except Exception as e:
                raise HTTPException(
                    status_code=400,
                    detail=f"Fichier {idx + 1} ({file.filename}): Impossible d'ouvrir l'image - {str(e)}"
                )
        
        logger.info(f"Processing {len(images)} invoice images")
        
        # Return streaming response
        return StreamingResponse(
            process_invoices_stream(
                images=images,
                ocr_processor=request.app.state.ocr_processor,
                llm_extractor=request.app.state.llm_extractor
            ),
            media_type="text/event-stream",
            headers={
                "Cache-Control": "no-cache",
                "X-Accel-Buffering": "no",
                "Connection": "keep-alive",
            }
        )
        
    except HTTPException:
        raise
    except Exception as e:
        logger.error(f"Error in analyze_invoices: {e}", exc_info=True)
        raise HTTPException(
            status_code=500,
            detail=f"Erreur lors de l'analyse: {str(e)}"
        )

@app.post("/api/analyze-bank-statement")
@limiter.limit("3/minute")
async def analyze_bank_statement(
    request: Request,
    file: UploadFile = File(...),
    ai_mode: bool = Form(True)
):
    """
    Analyze bank statement PDF and extract tables with SSE progress updates
    
    Rate limit: 3 requests per minute per IP
    """
    async def generate():
        try:
            filename = file.filename.lower() if file.filename else ""
            
            # Validate file type
            if not is_pdf_file(filename):
                yield f"data: {json.dumps({'status': 'error', 'error': 'Les relevés bancaires doivent être au format PDF uniquement'})}\n\n"
                return
                        
            # Read and validate file
            file_bytes = await file.read()
            validate_file_size(file_bytes)
            
            # Progress: 10% 
            yield f"data: {json.dumps({'status': 'processing', 'progress': 10, 'message': 'Validation du fichier...'})}\n\n"
                        
            pdf_processor = request.app.state.pdf_processor
            
            # Check if scanned PDF
            if pdf_processor.is_scanned_pdf(file_bytes):
                yield f"data: {json.dumps({'status': 'error', 'error': 'Les relevés bancaires doivent être au format PDF natif, pas scanné'})}\n\n"
                return
            
            # Progress callback for page-by-page processing
            async def progress_callback(progress: int):
                message = f"Traitement des pages... ({progress}%)"
                yield f"data: {json.dumps({'status': 'processing', 'progress': progress, 'message': message})}\n\n"
            
            # Create a queue for progress updates
            progress_queue = asyncio.Queue()
            
            async def queue_progress(progress: int):
                """Put progress updates in queue"""
                await progress_queue.put(progress)
            
            # Start extraction task
            extraction_task = asyncio.create_task(
                pdf_processor.extract_tables_from_pdf(
                    file_bytes, 
                    ai_mode=ai_mode,
                    progress_callback=queue_progress
                )
            )
            
            # Monitor progress and yield updates
            last_progress = 10
            while not extraction_task.done():
                try:
                    # Wait for progress update with timeout
                    progress = await asyncio.wait_for(progress_queue.get(), timeout=0.5)
                    
                    if progress > last_progress:
                        last_progress = progress
                        yield f"data: {json.dumps({'status': 'processing', 'progress': progress, 'message': 'Extraction des tableaux...'})}\n\n"
                        
                except asyncio.TimeoutError:
                    # No progress update, just continue waiting
                    continue
            
            # Get the extraction result
            try:
                tables = await extraction_task
            except Exception as e:
                logger.error(f"Error during extraction: {e}", exc_info=True)
                yield f"data: {json.dumps({'status': 'error', 'error': f'Erreur extraction: {str(e)}'})}\n\n"
                return
            
            # Progress: 90% - Tables extracted
            yield f"data: {json.dumps({'status': 'processing', 'progress': 90, 'message': 'Finalisation...'})}\n\n"
            
            # Generate cache ID and store tables
            cache_id = str(uuid.uuid4())
            tables_cache[cache_id] = {
                'tables': tables,
                'timestamp': asyncio.get_event_loop().time()
            }
            
            # Progress: 100% - Completed
            yield f"data: {json.dumps({'status': 'completed', 'progress': 100, 'data': {'cache_id': cache_id, 'table_count': len(tables)}})}\n\n"
            
            logger.info(f"Bank statement processed successfully: {len(tables)} tables extracted")
            
        except HTTPException as he:
            yield f"data: {json.dumps({'status': 'error', 'error': he.detail})}\n\n"
        except Exception as e:
            logger.error(f"Error analyzing bank statement: {e}", exc_info=True)
            yield f"data: {json.dumps({'status': 'error', 'error': f'Erreur analyse: {str(e)}'})}\n\n"
    
    return StreamingResponse(
        generate(),
        media_type="text/event-stream",
        headers={
            "Cache-Control": "no-cache",
            "X-Accel-Buffering": "no",
        }
    )


@app.post("/api/save-invoices")
@limiter.limit("10/minute")
async def save_invoices(
    request: Request, 
    save_request: SaveInvoicesRequest,
    current_user: dict = Depends(get_current_user)
):
    """
    Save extracted invoices to database
    
    Automatically associates invoices with authenticated user
    Rate limit: 10 requests per minute per IP
    """
    try:
        db: DatabaseManager = request.app.state.db
        
        # Get client email from authenticated user
        client_email = current_user['email']
        
        # Insert invoices into database with client_email
        invoice_ids = await db.insert_invoices_batch(save_request.invoices, client_email)

        logger.info(f"Successfully saved {len(invoice_ids)} invoices for user")
        
        return JSONResponse(
            status_code=200,
            content={
                "message": f"{len(invoice_ids)} facture(s) enregistrée(s) avec succès",
                "invoice_ids": invoice_ids,
                "count": len(invoice_ids),
                "client_email": client_email
            }
        )
        
    except HTTPException:
        raise
    except Exception as e:
        logger.error(f"Error saving invoices: {e}", exc_info=True)
        raise HTTPException(
            status_code=500,
            detail=f"Erreur lors de l'enregistrement des factures: {str(e)}"
        )


@app.post("/api/save-bank-statement")
@limiter.limit("10/minute")
async def save_bank_statement(
    request: Request,
    file: UploadFile = File(...),
    bank_name: str = Form(...),
    current_user: dict = Depends(get_current_user)
):
    """
    Save bank statement Excel file to Google Drive
    
    The file will be organized in the following structure:
    Root Folder / {bank_name} / {user_email} / {filename}
    
    Rate limit: 10 requests per minute per IP
    """
    try:
        # Validate file type
        filename = file.filename.lower() if file.filename else ""
        if not is_excel_file(filename):
            raise HTTPException(
                status_code=400,
                detail=f"Le fichier doit être au format Excel (.xlsx ou .xls). Formats supportés: {', '.join(SUPPORTED_EXCEL_FORMATS)}"
            )
        
        # Read and validate file
        file_bytes = await file.read()
        validate_file_size(file_bytes)
        
        # Validate bank name
        if not bank_name or len(bank_name.strip()) == 0:
            raise HTTPException(
                status_code=400,
                detail="Le nom de la banque est requis"
            )
        
        bank_name = bank_name.strip()
        user_email = current_user['email']
        original_filename = file.filename
        
        logger.info(f"Saving bank statement: {original_filename} for user: {user_email}, bank: {bank_name}")
        
        # Upload to Google Drive
        result = await save_document(
            bank_name=bank_name,
            user_email=user_email,
            file_bytes=file_bytes,
            file_name=original_filename
        )
        
        logger.info(f"Successfully saved bank statement to Google Drive.")
        
        return JSONResponse(
            status_code=200,
            content={
                "message": "Relevé bancaire enregistré avec succès",
                "file_name": original_filename,
                "bank_name": bank_name,
                "user_email": user_email,
                "drive_file_id": result['file_id'],
                "folder_structure": {
                    "root_folder_id": result['root_folder_id'],
                    "bank_folder_id": result['bank_folder_id'],
                    "user_folder_id": result['user_folder_id']
                }
            }
        )
        
    except HTTPException:
        raise
    except Exception as e:
        logger.error(f"Error saving bank statement: {e}", exc_info=True)
        raise HTTPException(
            status_code=500,
            detail=f"Erreur lors de l'enregistrement du relevé bancaire: {str(e)}"
        )


@app.post("/api/download-excel")
@limiter.limit("30/minute")
async def download_excel(request: Request, cache_id: str = Form(...)):
    """
    Download Excel file from cached bank statement data
    
    Rate limit: 30 requests per minute per IP
    """
    try:
        # Cleanup expired cache
        await cleanup_expired_cache()
        
        # Retrieve cached tables
        cached_data = tables_cache.pop(cache_id, None)
        
        if not cached_data:
            raise HTTPException(
                status_code=404,
                detail="Cache ID introuvable ou expiré"
            )
        
        tables = cached_data['tables']
        
        # Convert tables to Excel
        excel_bytes = request.app.state.pdf_processor.tables_to_excel(tables)
        
        logger.info(f"Excel file generated")
        
        return StreamingResponse(
            io.BytesIO(excel_bytes),
            media_type="application/vnd.openxmlformats-officedocument.spreadsheetml.sheet",
            headers={
                "Content-Disposition": "attachment; filename=bank_statement.xlsx"
            }
        )
        
    except HTTPException:
        raise
    except Exception as e:
        logger.error(f"Error downloading Excel: {e}", exc_info=True)
        raise HTTPException(
            status_code=500,
            detail=f"Échec du téléchargement Excel: {str(e)}"
        )

@app.get("/health")
async def health_check(request: Request):
    """
    Comprehensive health check endpoint with database connection test
    
    No rate limit applied to health checks
    """
    health_status = {
        "status": "healthy",
        "version": "2.0.0",
        "timestamp": asyncio.get_event_loop().time(),
        "cache_entries": len(tables_cache),
        "supported_formats": {
            "invoices": list(SUPPORTED_INVOICE_FORMATS),
            "bank_statements": list(SUPPORTED_BANK_FORMATS),
            "excel_files": list(SUPPORTED_EXCEL_FORMATS)
        }
    }
    
    # Test database connection
    try:
        db: DatabaseManager = request.app.state.db
        db_healthy = await db.health_check()
        health_status["database"] = "connected" if db_healthy else "unhealthy"
        
        if not db_healthy:
            health_status["status"] = "degraded"
            
    except Exception as e:
        logger.error(f"Database health check failed: {e}")
        health_status["database"] = f"error: {str(e)}"
        health_status["status"] = "degraded"
    
    # Test services
    try:
        services_status = {
            "pdf_processor": hasattr(request.app.state, 'pdf_processor'),
            "ocr_processor": hasattr(request.app.state, 'ocr_processor'),
            "llm_extractor": hasattr(request.app.state, 'llm_extractor')
        }
        health_status["services"] = services_status
        
        if not all(services_status.values()):
            health_status["status"] = "degraded"
            
    except Exception as e:
        logger.error(f"Services health check failed: {e}")
        health_status["services"] = f"error: {str(e)}"
        health_status["status"] = "degraded"
    
    status_code = 200 if health_status["status"] == "healthy" else 503
    
    return JSONResponse(
        status_code=status_code,
        content=health_status
    )


if __name__ == "__main__":
    import uvicorn
    uvicorn.run(
        app,
        host=os.getenv("HOST", "0.0.0.0"),
        port=int(os.getenv("PORT", "8000")),
        log_level=os.getenv("LOG_LEVEL", "info"),
        access_log=True
    )