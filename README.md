# Taxdoc OCR

Taxdoc-OCR is an example template **FASTAPI** application for automated processing of invoices and bank statements. It uses OCR and LLM technologies to extract structured data from documents, supporting French-Canadian formats with TPS/TVQ tax handling.

## Features

- Multi-format support: PDF, PNG, JPG/JPEG for invoices; native or scanned PDF for bank statements
- OCR + LLM extraction: Mistral OCR (`mistral-ocr-latest`) + an OpenRouter LLM via LangChain (default `mistralai/mistral-large-4-0`) with structured output
- Bank statements: [pdf-inspector](https://github.com/firecrawl/pdf-inspector) for fast native table detection, Mistral OCR only for pages that need it
- Monitoring: LangSmith tracing of every OCR call, LLM call and pipeline run
- Real-time processing: Server-Sent Events (SSE) with progress tracking and bounded concurrency
- Confidence scoring: per-field confidence, capped by Mistral OCR page confidence and lowered when sous-total + taxes ≠ total
- Editable results: Inline editing of extracted data before saving
- Bank statement workflow: PDF → Excel table extraction → download/edit → Google Drive upload
- Invoice workflow: Multi-page PDF conversion to PNG → batch OCR/LLM → database save
- Rate limiting and validation: File size (15MB max), format checks, IP-based limits
- Production-ready: Docker Compose deployment with PostgreSQL, Nginx reverse proxy, Let's Encrypt SSL
- Authentication: JWT-based user sessions with data association
- Responsive UI: Drag-drop upload, zoomable previews, step-by-step wizards

## Screenshots

### Invoice Processing Workflow
1. **Upload**: Drag-drop multiple PDFs/images (auto-converts PDF pages to PNG previews)
2. **Preview**: Zoomable page navigation with delete controls (max 50 pages)
3. **Analyze**: Real-time SSE progress bar during OCR+LLM extraction
4. **Review/Edit**: Editable fields per invoice with confidence indicators (green>80%, yellow>60%, red<60%)
5. **Save**: Batch database insertion linked to authenticated user

### Bank Statement Workflow
1. **Upload**: Single PDF (native or scanned)
2. **Analyze**: AI-enhanced table extraction with page-by-page progress
3. **Download**: Auto-generated Excel file with extracted tables
4. **Edit**: Modify Excel locally if needed
5. **Upload/Save**: Organized Google Drive storage: `Root/{Bank}/{User_Email}/{filename}.xlsx`

### Technology Stack

| Component | Technology |
|-----------|------------|
| Backend | FastAPI, Python 3.12 |
| Frontend | React 18+, Vite, Tailwind CSS, shadcn/ui |
| OCR | Mistral OCR + OpenCV/Pillow preprocessing (orientation, deskew, resize, contrast) |
| LLM | OpenRouter via LangChain (`langchain-openrouter`), structured output |
| Monitoring | LangSmith |
| PDF | pdf-inspector, openpyxl |
| Database | PostgreSQL 15+ (asyncpg) |
| Auth | JWT (python-jose), bcrypt |
| Deployment | Docker Compose, Nginx, Certbot |
| File Upload | Streaming, multipart, 15MB limit |

## Quick Start (Docker)

1. **Setup**
```bash
cd Invoice-Analyzer-OCR
cp backend/.env.example backend/.env  # Edit with your values
cp .env.example .env                  # Database creds
```

2. **Environment Variables** (key ones)
```
POSTGRES_USER=postgres
POSTGRES_PASSWORD=your_secure_password
POSTGRES_DB=invoice_analyzer
OPENROUTER_API_KEY=your_openrouter_key
MISTRAL_API_KEY=your_mistral_key
LANGSMITH_TRACING=true
LANGSMITH_API_KEY=your_langsmith_key
ENVIRONMENT=production
```

3. **Run Production Stack**
```bash
docker compose up --build -d
# Access: http://localhost (or your domain)
```

4. **SSL (Production)**
- Mount `./ssl` volume with certs
- Certbot auto-renews certificates

## Local Development

### Backend
```bash
cd backend
python -m venv .venv
source .venv/bin/activate  # Linux/Mac
# or .venv\Scripts\activate  # Windows

pip install -r requirements.txt
uvicorn main:app --reload --host 0.0.0.0 --port 8000
# API docs: http://localhost:8000/docs
```

### Frontend
```bash
cd frontend
npm install  # or bun install
npm run dev
# App: http://localhost:5173
```

### Database
```bash
docker run --name invoice-postgres -e POSTGRES_PASSWORD=pass -p 5432:5432 -d postgres:15-alpine
# Init with ./db.sql
```

## API Reference

All endpoints return JSON or SSE streams. Auth via `Authorization: Bearer <token>`

### Health Check
```
GET /health
```
Response: `{ "status": "healthy", "database": "connected", "version": "3.0.0" }`

### Analyze Invoices (SSE)
```
POST /api/analyze-invoices
Content-Type: multipart/form-data
(files: multiple PNG/JPG/PDF pages)
```
Stream: `{ "status": "processing", "progress": 42, "current_page": 5, "total_pages": 12 }`
Final: `{ "status": "completed", "data": [{ "fournisseur": {"value": "ABC Inc", "confidence": 0.92}, ... }] }`

### Analyze Bank Statement (SSE)
```
POST /api/analyze-bank-statement
Content-Type: multipart/form-data
(file: PDF, ai_mode: boolean)
```
Final: `{ "status": "completed", "data": {"cache_id": "uuid", "table_count": 8} }`

### Download Excel
```
POST /api/download-excel
(cache_id: string)
```
Returns: `bank_statement.xlsx`

### Save Invoices
```
POST /api/save-invoices
Content-Type: application/json
{
  "invoices": [
    {
      "fournisseur": {"value": "ABC", "confidence": 0.92},
      "total": {"value": "1250.00", "confidence": 0.98},
      ...
    }
  ]
}
```
Response: `{ "message": "5 factures enregistrées", "invoice_ids": [...] }`

### Save Bank Statement
```
POST /api/save-bank-statement
Content-Type: multipart/form-data
(file: XLSX, bank_name: string)
```

## Production Deployment

1. **Domain & SSL**: Update `nginx.conf`, mount SSL volumes
2. **Environment**: Set all `.env` vars (DB creds, OPENROUTER_API_KEY and MISTRAL_API_KEY required)
3. **Scaling**: Multiple `app` replicas behind Nginx
4. **Monitoring**: Check `/health`, logs in `app.log`
5. **Backup**: PostgreSQL volume + Google Drive organization

```
docker compose -f docker-compose.prod.yml up --build -d
```

## Environment Variables

| Variable | Required | Description | Default |
|----------|----------|-------------|---------|
| OPENROUTER_API_KEY | Yes | OpenRouter API key | - |
| LLM_MODEL | No | OpenRouter model id | mistralai/mistral-large-4-0 |
| MISTRAL_API_KEY | Yes | Mistral API key (OCR) | - |
| OCR_MODEL | No | Mistral OCR model | mistral-ocr-latest |
| LANGSMITH_TRACING / LANGSMITH_API_KEY / LANGSMITH_PROJECT | No | LangSmith monitoring | off |
| CORS_ORIGINS | No | Comma-separated allowed origins | http://localhost:8080 |
| MAX_PDF_PAGES | No | Max bank statement pages | 20 |
| POSTGRES_* | Yes | Database connection | - |
| JWT_SECRET_KEY | Yes | ≥32 chars (`openssl rand -hex 32`); app refuses to start otherwise | - |
| ENVIRONMENT | No | dev/production | dev |

## Testing

1. **Health**: `curl http://localhost/health`
2. **Sample Invoice**: Upload PNG invoice image
3. **Bank PDF**: Test a native PDF, then a scanned one (routed to Mistral OCR)
4. **SSE**: Watch browser Network tab for `text/event-stream`

## Troubleshooting

- **Traces**: Open the LangSmith project to inspect each OCR/LLM call, latency and tokens
- **Rate limit**: 3/min for analysis, 10/min saves
- **Quota**: Check OpenRouter and Mistral console usage

## License

MIT License - see LICENSE file.

