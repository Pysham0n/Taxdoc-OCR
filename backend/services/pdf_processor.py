import camelot
import io
import logging
import os
import asyncio
import aiohttp
import tempfile
import concurrent.futures
from typing import List, Optional, Dict, Any, Tuple, Callable
from contextlib import contextmanager
from pdf2image import convert_from_bytes
from PIL import Image
import fitz  # PyMuPDF
import pandas as pd
import base64

logger = logging.getLogger(__name__)


class PDFProcessorConfig:
    """Configuration for PDF processor"""
    MAX_PAGES = 20
    DPI = 300
    PREVIEW_MAX_WIDTH = 800
    GEMINI_TIMEOUT = 120
    GEMINI_MODEL = "gemini-2.5-flash"  
    MAX_WORKERS = 3 
    TEMP_DIR = None


class PDFProcessorError(Exception):
    """Base exception for PDF processor errors"""
    pass


class PDFValidationError(PDFProcessorError):
    """PDF validation failed"""
    pass


class PDFProcessingError(PDFProcessorError):
    """PDF processing failed"""
    pass


class PDFProcessor:
    """
    PDF processor for text and table extraction with page-by-page processing
    Utilizes PyMuPDF for text extraction and Camelot for table extraction
    Integrates with Google Gemini API for AI-based table extraction
    """
    
    def __init__(
        self,
        gemini_api_key: Optional[str] = None,
        config: Optional[PDFProcessorConfig] = None
    ):
        """
        Initialize PDF processor
        
        Args:
            gemini_api_key: Google Gemini API key for AI extraction
            config: Configuration object (uses defaults if None)
        """
        self.gemini_api_key = gemini_api_key
        self.config = config or PDFProcessorConfig()
        self.executor = concurrent.futures.ThreadPoolExecutor(
            max_workers=self.config.MAX_WORKERS,
            thread_name_prefix="pdf_worker"
        )
        logger.info(f"PDFProcessor initialized with {self.config.MAX_WORKERS} workers")

    def __del__(self):
        """Cleanup executor on deletion"""
        if hasattr(self, 'executor'):
            self.executor.shutdown(wait=False)

    async def shutdown(self):
        """Gracefully shutdown executor"""
        if hasattr(self, 'executor'):
            self.executor.shutdown(wait=True)
            logger.info("PDFProcessor executor shut down")

    @contextmanager
    def _temp_pdf_file(self, pdf_bytes: bytes):
        """
        Context manager for temporary PDF files with guaranteed cleanup
        
        Args:
            pdf_bytes: PDF content as bytes
            
        Yields:
            Path to temporary PDF file
        """
        tmp_file = None
        try:
            tmp_file = tempfile.NamedTemporaryFile(
                delete=False,
                suffix='.pdf',
                dir=self.config.TEMP_DIR
            )
            tmp_file.write(pdf_bytes)
            tmp_file.flush()
            tmp_path = tmp_file.name
            tmp_file.close()
            
            yield tmp_path
            
        except Exception as e:
            logger.error(f"Error creating temp file: {e}")
            raise PDFProcessingError(f"Failed to create temporary file: {e}")
        finally:
            if tmp_file:
                try:
                    if os.path.exists(tmp_file.name):
                        os.unlink(tmp_file.name)
                except Exception as e:
                    logger.warning(f"Failed to cleanup temp file: {e}")

    def _validate_pdf(self, pdf_bytes: bytes) -> int:
        """
        Validate PDF before processing
        
        Args:
            pdf_bytes: PDF content as bytes
            
        Returns:
            Number of pages in PDF
            
        Raises:
            PDFValidationError: If validation fails
        """
        if not pdf_bytes.startswith(b'%PDF'):
            raise PDFValidationError("Invalid PDF format")
        
        try:
            doc = fitz.open(stream=pdf_bytes, filetype="pdf")
            page_count = doc.page_count
            doc.close()
            
            if page_count > self.config.MAX_PAGES:
                raise PDFValidationError(
                    f"PDF has {page_count} pages, maximum is {self.config.MAX_PAGES}"
                )
            
            return page_count
                
        except PDFValidationError:
            raise
        except Exception as e:
            raise PDFValidationError(f"Could not validate PDF: {e}")

    async def _generate_content(
        self,
        prompt: str,
        pdf_bytes: Optional[bytes] = None,
        max_retries: int = 3
    ) -> str:
        """
        Generate content from Gemini API with retry logic
        
        Args:
            prompt: Prompt text
            pdf_bytes: Optional PDF file as bytes for vision capabilities
            max_retries: Maximum number of retry attempts
            
        Returns:
            Generated content text
            
        Raises:
            RuntimeError: If API call fails after retries
        """
        if not self.gemini_api_key:
            raise RuntimeError("Gemini API key not configured")
        
        url = f"https://generativelanguage.googleapis.com/v1beta/models/{self.config.GEMINI_MODEL}:generateContent?key={self.gemini_api_key}"
        headers = {'Content-Type': 'application/json'}

        parts = [{"text": prompt}]
        
        # Add PDF if provided
        if pdf_bytes:
            pdf_base64 = base64.b64encode(pdf_bytes).decode('utf-8')
            parts.append({
                "inline_data": {
                    "mime_type": "application/pdf",
                    "data": pdf_base64
                }
            })

        data = {
            "contents": [{
                "role": "user",
                "parts": parts
            }]
        }

        for attempt in range(max_retries):
            try:
                timeout_cfg = aiohttp.ClientTimeout(total=self.config.GEMINI_TIMEOUT)
                async with aiohttp.ClientSession(timeout=timeout_cfg) as session:
                    async with session.post(url, headers=headers, json=data) as resp:
                        resp_json = await resp.json()

                if "error" in resp_json:
                    error_msg = resp_json['error'].get('message', str(resp_json['error']))
                    raise ValueError(f"Gemini API Error: {error_msg}")

                return resp_json["candidates"][0]["content"]["parts"][0]["text"]

            except asyncio.TimeoutError:
                logger.warning(f"Gemini API timeout on attempt {attempt + 1}/{max_retries}")
                if attempt == max_retries - 1:
                    raise TimeoutError(f"Gemini API call exceeded {self.config.GEMINI_TIMEOUT}s timeout after {max_retries} attempts")
                await asyncio.sleep(2 ** attempt)
                
            except Exception as e:
                logger.error(f"Gemini API error on attempt {attempt + 1}/{max_retries}: {e}")
                if attempt == max_retries - 1:
                    raise RuntimeError(f"Error calling Gemini API after {max_retries} attempts: {e}")
                await asyncio.sleep(2 ** attempt)

    @staticmethod
    def _normalize_text(text: str) -> str:
        """
        Normalize text for comparison
        
        Args:
            text: Text to normalize
            
        Returns:
            Normalized text
        """
        if not text:
            return ""
        return " ".join(str(text).lower().strip().split())

    @staticmethod
    def _get_column_signature(headers: List[str]) -> str:
        """
        Create a signature for table columns to detect continuation tables
        
        Args:
            headers: List of header strings
            
        Returns:
            Normalized column signature
        """
        normalized = [PDFProcessor._normalize_text(h) for h in headers if h]
        return "|".join(normalized)
    
    def _merge_continuation_tables(self, tables: List[Dict[str, Any]]) -> List[Dict[str, Any]]:
        """
        Merge tables with matching column structures across all pages.
        Groups tables by column signature and merges those on consecutive pages.
        """
        if not tables:
            return []
        
        # Group tables by their column signature
        signature_groups = {}
        
        for table in tables:
            sig = table['column_signature']
            if not sig:  # Skip tables without valid signatures
                continue
                
            if sig not in signature_groups:
                signature_groups[sig] = []
            signature_groups[sig].append(table)
        
        merged_tables = []
        processed_table_ids = set()
        
        # Process each signature group
        for signature, group_tables in signature_groups.items():
            # Sort by page number to ensure proper order
            group_tables.sort(key=lambda t: (t['page_num'], t['table_num']))            
            i = 0
            while i < len(group_tables):
                current_table = group_tables[i]
                table_id = (current_table['page_num'], current_table['table_num'])
                
                # Skip if already processed
                if table_id in processed_table_ids:
                    i += 1
                    continue
                
                # Start building merged table
                merged_data = list(current_table['table_data'])
                current_headers = current_table['headers']
                pages_merged = [current_table['page_num']]
                processed_table_ids.add(table_id)
                
                # Look for consecutive page continuations
                last_page = current_table['page_num']
                
                for j in range(i + 1, len(group_tables)):
                    next_table = group_tables[j]
                    next_table_id = (next_table['page_num'], next_table['table_num'])
                    
                    # Skip if already processed
                    if next_table_id in processed_table_ids:
                        continue
                    
                    # Check if next table is on consecutive page
                    if next_table['page_num'] == last_page + 1:
                        logger.info(
                            f"Merging: Page {next_table['page_num']} table "
                            f"into Page {current_table['page_num']} table"
                        )
                        
                        # Get data without header row
                        continuation_data = next_table['table_data'][1:]
                        
                        # Check if first row is duplicate header
                        if len(continuation_data) > 0:
                            first_row = continuation_data[0]
                            normalized_headers = [self._normalize_text(str(h)) for h in current_headers]
                            normalized_first_row = [self._normalize_text(str(cell)) for cell in first_row]
                            
                            if normalized_headers == normalized_first_row:
                                logger.info(
                                    f"Detected duplicate header in row 1 of "
                                    f"Page {next_table['page_num']}, removing it"
                                )
                                continuation_data = continuation_data[1:]
                        
                        # Merge the data
                        merged_data.extend(continuation_data)
                        pages_merged.append(next_table['page_num'])
                        processed_table_ids.add(next_table_id)
                        last_page = next_table['page_num']
                    
                    elif next_table['page_num'] > last_page + 1:
                        # Gap in pages - stop merging for this sequence
                        break
                
                # Create merged table entry
                merged_table = {
                    'page_num': current_table['page_num'],
                    'pages_spanned': pages_merged,
                    'table_num': current_table['table_num'],
                    'table_data': merged_data,
                    'bbox': current_table.get('bbox'),
                    'row_count': len(merged_data),
                    'col_count': current_table['col_count'],
                    'column_signature': signature,
                    'headers': current_headers
                }
                
                merged_tables.append(merged_table)
                i += 1
        
        # Add tables with no signature
        for table in tables:
            table_id = (table['page_num'], table['table_num'])
            if table_id not in processed_table_ids and not table['column_signature']:
                logger.info(f"Adding ungrouped table from page {table['page_num']}")
                merged_tables.append(table)
        
        # Sort final tables by original page and table number
        merged_tables.sort(key=lambda t: (t['page_num'], t['table_num']))
        
        logger.info(f"Merged {len(tables)} tables into {len(merged_tables)} final table(s)")
        return merged_tables

    def _pdf_to_images_sync(self, pdf_bytes: bytes, dpi: int) -> List[Image.Image]:
        """
        Synchronous version of PDF to images conversion
        
        Args:
            pdf_bytes: PDF file as bytes
            dpi: Resolution for conversion
            
        Returns:
            List of PIL Images
        """
        try:
            images = convert_from_bytes(pdf_bytes, dpi=dpi)
            logger.info(f"Converted PDF to {len(images)} images at {dpi} DPI")
            return images
        except Exception as e:
            logger.error(f"Error converting PDF to images: {e}", exc_info=True)
            raise PDFProcessingError(f"Failed to convert PDF to images: {e}")

    async def pdf_to_images(
        self,
        pdf_bytes: bytes,
        dpi: Optional[int] = None
    ) -> List[Image.Image]:
        """
        Convert PDF pages to images for OCR processing (async)
        
        Args:
            pdf_bytes: PDF file as bytes
            dpi: Resolution for conversion (uses config default if None)
            
        Returns:
            List of PIL Images
        """
        page_count = self._validate_pdf(pdf_bytes)
        dpi = dpi or self.config.DPI
        
        loop = asyncio.get_event_loop()
        return await loop.run_in_executor(
            self.executor,
            self._pdf_to_images_sync,
            pdf_bytes,
            dpi
        )

    def extract_text_from_pdf(self, pdf_bytes: bytes) -> str:
        """
        Extract text from PDF using PyMuPDF
        
        Args:
            pdf_bytes: PDF file as bytes
            
        Returns:
            Extracted text from all pages
        """
        self._validate_pdf(pdf_bytes)
        
        try:
            doc = fitz.open(stream=pdf_bytes, filetype="pdf")
            text = ""
            
            for page_num in range(doc.page_count):
                page = doc[page_num]
                text += page.get_text()
            
            doc.close()
            logger.info(f"Extracted {len(text)} characters from PDF")
            return text
            
        except Exception as e:
            logger.error(f"Error extracting text from PDF: {e}", exc_info=True)
            return ""

    def is_scanned_pdf(self, pdf_bytes: bytes) -> bool:
        """
        Determine if PDF is scanned (image-based) or has extractable text
        
        Args:
            pdf_bytes: PDF file as bytes
            
        Returns:
            True if scanned (needs OCR), False if has text
        """
        text = self.extract_text_from_pdf(pdf_bytes)
        is_scanned = len(text.strip()) < 100
        
        logger.info(f"PDF classification: {'Scanned' if is_scanned else 'Text-based'}")
        return is_scanned

    def get_pdf_preview(
        self,
        pdf_bytes: bytes,
        page_num: int = 0,
        max_width: int = 800
    ) -> bytes:
        """
        Generate PDF preview image
        
        Args:
            pdf_bytes: PDF file as bytes
            page_num: Page number to preview
            max_width: Maximum width for preview
            
        Returns:
            JPEG image bytes
        """
        try:
            doc = fitz.open(stream=pdf_bytes, filetype="pdf")
            
            if page_num >= doc.page_count:
                page_num = 0
                
            page = doc[page_num]
            zoom = max_width / page.rect.width
            mat = fitz.Matrix(zoom, zoom)
            
            pix = page.get_pixmap(matrix=mat)
            img_bytes = pix.tobytes("jpeg")
            
            doc.close()
            return img_bytes
            
        except Exception as e:
            logger.error(f"Error generating PDF preview: {e}", exc_info=True)
            raise PDFProcessingError(f"Failed to generate preview: {e}")

    def _extract_single_page_sync(
        self,
        tmp_path: str,
        page_num: int,
        flavor: str
    ) -> List[camelot.core.Table]:
        """
        Extract tables from a single page using Camelot
        
        Args:
            tmp_path: Path to temporary PDF file
            page_num: Page number (1-indexed)
            flavor: Camelot flavor ('lattice' or 'stream')
            
        Returns:
            List of Camelot tables from this page
        """
        try:
            tables = camelot.read_pdf(tmp_path, flavor=flavor, pages=str(page_num))
            logger.info(f"Page {page_num}: Found {tables.n} tables using {flavor}")
            return tables
        except Exception as e:
            logger.error(f"Error extracting tables from page {page_num} with {flavor}: {e}")
            return []

    async def _process_page_with_camelot(
        self,
        tmp_path: str,
        page_num: int
    ) -> Dict[str, Any]:
        """
        Process a single page with Camelot (tries both flavors)
        
        Args:
            tmp_path: Path to temporary PDF file
            page_num: Page number (1-indexed)
            
        Returns:
            Dictionary with page results
        """
        loop = asyncio.get_event_loop()
        
        try:
            # Try both flavors in parallel
            lattice_task = loop.run_in_executor(
                self.executor,
                self._extract_single_page_sync,
                tmp_path,
                page_num,
                'lattice'
            )
            
            stream_task = loop.run_in_executor(
                self.executor,
                self._extract_single_page_sync,
                tmp_path,
                page_num,
                'stream'
            )
            
            lattice_tables, stream_tables = await asyncio.gather(lattice_task, stream_task)
            
            # Choose the method with more tables
            if len(lattice_tables) >= len(stream_tables):
                tables = lattice_tables
                method = 'lattice'
            else:
                tables = stream_tables
                method = 'stream'
            
            page_tables = []
            
            for i, table in enumerate(tables, start=1):
                headers = table.df.iloc[0].tolist() if len(table.df) > 0 else []
                
                # Get raw CSV string
                csv_buffer = io.StringIO()
                table.df.to_csv(csv_buffer, index=False)
                raw_csv = csv_buffer.getvalue()
                
                # Parse CSV to get table data
                try:
                    csv_data = io.StringIO(raw_csv)
                    final_df = pd.read_csv(csv_data, on_bad_lines='warn', engine='python')
                    
                    table_data = [final_df.columns.tolist()] + final_df.values.tolist()
                    
                    table_info = {
                        'table_num': i,
                        'page_num': page_num,
                        'csv': raw_csv,
                        'table_data': table_data,
                        'headers': headers,
                        'column_signature': self._get_column_signature(final_df.columns.tolist()),
                        'row_count': len(table.df),
                        'col_count': len(final_df.columns),
                        'accuracy': table.accuracy,
                        'whitespace': table.whitespace,
                        'shape': table.df.shape,
                        'bbox': getattr(table, '_bbox', None),
                    }
                    
                    page_tables.append(table_info)
                    
                except Exception as e:
                    logger.error(f"Error parsing table {i} on page {page_num}: {e}")
                    continue
            
            return {
                'page_number': page_num,
                'tables': page_tables,
                'method': method
            }
            
        except Exception as e:
            logger.error(f"Error processing page {page_num}: {e}")
            return {
                'page_number': page_num,
                'tables': [],
                'error': str(e)
            }

    def _extract_page_as_pdf(self, pdf_bytes: bytes, page_num: int) -> bytes:
        """
        Extract a single page from PDF as a new PDF
        
        Args:
            pdf_bytes: Full PDF content
            page_num: Page number (0-indexed)
            
        Returns:
            Single-page PDF as bytes
        """
        try:
            doc = fitz.open(stream=pdf_bytes, filetype="pdf")
            
            # Create new PDF with single page
            new_doc = fitz.open()
            new_doc.insert_pdf(doc, from_page=page_num, to_page=page_num)
            
            # Convert to bytes
            page_bytes = new_doc.tobytes()
            
            doc.close()
            new_doc.close()
            
            return page_bytes
            
        except Exception as e:
            logger.error(f"Error extracting page {page_num}: {e}")
            raise PDFProcessingError(f"Failed to extract page: {e}")

    async def _process_page_with_ai(
        self,
        pdf_bytes: bytes,
        page_num: int
    ) -> Dict[str, Any]:
        """
        Process a single page with Gemini AI
        
        Args:
            pdf_bytes: Single-page PDF content
            page_num: Page number (1-indexed for display)
            
        Returns:
            Dictionary with page results
        """
        prompt = f"""Analyze page {page_num} of this PDF document and extract ALL tables you find on this page.

For each table, provide the table data in CSV format.

Format your response as follows:
TABLE 1
CSV:
```csv
[csv_data_here]
```

TABLE 2
CSV:
```csv
[csv_data_here]
```

Rules:
- Extract ALL tables from this page
- Preserve all data exactly as it appears
- Include headers if present
- Use proper CSV formatting with quoted fields if necessary
- Number tables sequentially on this page
- If no tables exist on this page, respond with "NO TABLES"
"""

        try:
            response = await self._generate_content(prompt=prompt, pdf_bytes=pdf_bytes)
            
            # Check for no tables
            if "NO TABLES" in response.upper() and "```" not in response:
                return {
                    'page_number': page_num,
                    'tables': []
                }
            
            # Parse the AI response
            page_tables = []
            table_blocks = response.split('TABLE ')[1:]  # Skip first empty split
            
            for idx, block in enumerate(table_blocks, start=1):
                try:
                    # Extract CSV data
                    if '```csv' in block:
                        csv_data = block.split('```csv')[1].split('```')[0].strip()
                    elif '```' in block:
                        csv_data = block.split('```')[1].split('```')[0].strip()
                    else:
                        # Try to find CSV data after "CSV:" marker
                        csv_start = block.find('CSV:')
                        if csv_start != -1:
                            csv_data = block[csv_start + 4:].strip()
                        else:
                            continue
                    
                    # Parse CSV
                    csv_io = io.StringIO(csv_data)
                    df = pd.read_csv(csv_io, on_bad_lines='warn', engine='python')
                    
                    table_data = [df.columns.tolist()] + df.values.tolist()
                    
                    table_info = {
                        'table_num': idx,
                        'page_num': page_num,
                        'csv': csv_data,
                        'table_data': table_data,
                        'headers': df.columns.tolist(),
                        'column_signature': self._get_column_signature(df.columns.tolist()),
                        'row_count': len(df),
                        'col_count': len(df.columns),
                    }
                    
                    page_tables.append(table_info)
                    
                except Exception as e:
                    logger.error(f"Error parsing AI table {idx} on page {page_num}: {e}")
                    continue
            
            return {
                'page_number': page_num,
                'tables': page_tables
            }
            
        except Exception as e:
            logger.error(f"AI extraction failed for page {page_num}: {e}")
            return {
                'page_number': page_num,
                'tables': [],
                'error': str(e)
            }

    async def extract_tables_from_pdf(
        self,
        pdf_bytes: bytes,
        ai_mode: bool = False,
        progress_callback: Optional[Callable[[int], None]] = None
    ) -> List[Dict[str, Any]]:
        """
        Extract tables from PDF with page-by-page processing and progress updates
        
        Args:
            pdf_bytes: PDF file as bytes
            ai_mode: If True, use Gemini AI for extraction; otherwise use Camelot
            progress_callback: Optional callback function(progress_percent) for progress updates
            
        Returns:
            List of dictionaries containing table info
        """
        page_count = self._validate_pdf(pdf_bytes)
        
        logger.info(f"Starting extraction for {page_count} pages")
        
        # Create tasks for each page
        indexed_tasks = []
        
        if ai_mode and self.gemini_api_key:
            # AI mode: Extract each page as separate PDF and process
            for page_idx in range(page_count):
                page_num = page_idx + 1  # 1-indexed for display
                
                # Extract single page PDF
                page_pdf = self._extract_page_as_pdf(pdf_bytes, page_idx)
                
                # Create task
                task = self._process_page_with_ai(page_pdf, page_num)
                indexed_tasks.append((page_num, task))
                
        else:
            # Camelot mode: Use temporary file and process pages
            with self._temp_pdf_file(pdf_bytes) as tmp_path:
                for page_idx in range(page_count):
                    page_num = page_idx + 1  # 1-indexed
                    task = self._process_page_with_camelot(tmp_path, page_num)
                    indexed_tasks.append((page_num, task))
                
                # Process all pages in parallel with progress tracking
                batch_results = []
                completed_count = 0
                
                # Use as_completed to process results as they finish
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
                        
                        # Calculate progress
                        progress = 10 + int((completed_count / page_count) * 80)
                        
                        if progress_callback:
                            await progress_callback(progress)
                        
                        logger.info(f"Completed page {page_num}/{page_count} ({progress}%)")
                        
                    except Exception as e:
                        logger.error(f"Error processing page result: {e}")
                        continue
                
                # Sort results by page number to restore order
                batch_results.sort(key=lambda x: x[0])
        
        # For AI mode, process with progress tracking
        if ai_mode and self.gemini_api_key:
            batch_results = []
            completed_count = 0
            
            for coro in asyncio.as_completed([t[1] for t in indexed_tasks]):
                try:
                    result = await coro
                    
                    if isinstance(result, Exception):
                        logger.error(f"Task processing error: {result}")
                        continue
                    
                    page_num = result.get('page_number', 0)
                    batch_results.append((page_num, result))
                    completed_count += 1
                    
                    # Calculate progress
                    progress = 10 + int((completed_count / page_count) * 80)
                    
                    if progress_callback:
                        await progress_callback(progress)
                    
                    logger.info(f"Completed page {page_num}/{page_count} ({progress}%)")
                    
                except Exception as e:
                    logger.error(f"Error processing page result: {e}")
                    continue
            
            # Sort results by page number
            batch_results.sort(key=lambda x: x[0])
        
        # Flatten all tables from all pages
        all_tables = []
        table_counter = 1
        
        for page_num, page_result in batch_results:
            page_tables = page_result.get('tables', [])
            
            for table in page_tables:
                # Renumber tables globally
                table['table_num'] = table_counter
                table_counter += 1
                all_tables.append(table)
        
        logger.info(f"Extracted {len(all_tables)} tables from {page_count} pages")
        
        # Merge continuation tables (tables are already sorted by page)
        merged_tables = self._merge_continuation_tables(all_tables)
        
        # Final progress update
        if progress_callback:
            await progress_callback(90)
        
        return merged_tables

    @staticmethod
    def tables_to_excel(tables: List[Dict[str, Any]]) -> bytes:
        """
        Convert extracted tables to Excel bytes
        
        Args:
            tables: List of table dictionaries from extract_tables_from_pdf
            
        Returns:
            Excel file as bytes
        """
        try:
            from openpyxl import Workbook
            from openpyxl.styles import Font, PatternFill, Alignment
            
            wb = Workbook()
            if tables:
                wb.remove(wb.active)
            
            for idx, table_info in enumerate(tables, start=1):
                # Create sheet name
                pages_info = f"P{'-'.join(map(str, table_info.get('pages_spanned', [table_info['page_num']])))}"
                sheet_name = f"Table{idx}_{pages_info}"
                sheet_name = sheet_name[:31]  # Excel limit
                
                ws = wb.create_sheet(title=sheet_name)
                
                # Get table data
                table_data = table_info['table_data']
                headers = table_data[0]
                data_rows = table_data[1:]
                
                # Write headers
                for col_idx, header in enumerate(headers, start=1):
                    cell = ws.cell(row=1, column=col_idx)
                    cell.value = header
                    cell.font = Font(bold=True)
                    cell.fill = PatternFill(
                        start_color="CCCCCC",
                        end_color="CCCCCC",
                        fill_type="solid"
                    )
                    cell.alignment = Alignment(horizontal="center", vertical="center")
                
                # Write data
                for row_idx, row in enumerate(data_rows, start=2):
                    for col_idx, value in enumerate(row, start=1):
                        cell = ws.cell(row=row_idx, column=col_idx)
                        cell.value = value if pd.notna(value) else ""
                
                # Auto-adjust column widths
                for column in ws.columns:
                    max_length = 0
                    column_letter = column[0].column_letter
                    for cell in column:
                        try:
                            if len(str(cell.value)) > max_length:
                                max_length = len(str(cell.value))
                        except:
                            pass
                    adjusted_width = min(max_length + 2, 50)
                    ws.column_dimensions[column_letter].width = adjusted_width
            
            # Save to bytes
            excel_buffer = io.BytesIO()
            wb.save(excel_buffer)
            excel_buffer.seek(0)
            
            logger.info(f"Excel file created with {len(tables)} tables")
            return excel_buffer.getvalue()
            
        except Exception as e:
            logger.error(f"Error creating Excel file: {e}", exc_info=True)
            raise PDFProcessingError(f"Failed to create Excel file: {e}")