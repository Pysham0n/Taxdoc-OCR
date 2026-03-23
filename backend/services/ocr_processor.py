from PIL import Image
import numpy as np
import asyncio
import aiohttp
import io
import base64
import logging
import concurrent.futures
from typing import List, Union, Optional, Dict, Any
from dataclasses import dataclass
from .image_preprocessor import ImagePreprocessor

logger = logging.getLogger(__name__)


@dataclass
class OCRProcessorConfig:
    """Configuration for OCR processor"""
    GEMINI_MODEL = "gemini-2.5-flash"
    GEMINI_TIMEOUT = 120
    MIN_TEXT_LENGTH = 400
    MAX_RETRIES = 3
    RETRY_DELAY = 2
    MAX_CONCURRENT_REQUESTS = 3
    MAX_WORKERS = 4


class OCRProcessorError(Exception):
    """Base exception for OCR processor errors"""
    pass


class OCRProcessor:
    """
    OCR processor using Gemini Vision API
    Handles text extraction from images with proper async support
    """
    
    EXTRACTION_PROMPT = """Extract all text from this image. 
This is an invoice or document that may contain French and English text.
Please extract all visible text accurately, preserving the layout and structure as much as possible.
Include all numbers, dates, amounts, and other details.

Return the extracted text directly without any markdown formatting or explanations."""
    
    def __init__(
        self,
        gemini_api_key: str,
        config: Optional[OCRProcessorConfig] = None
    ):
        """
        Initialize OCR processor
        
        Args:
            gemini_api_key: Google Gemini API key
            config: Configuration object (uses defaults if None)
        """
        if not gemini_api_key:
            raise ValueError("Gemini API key is required")
        
        self.gemini_api_key = gemini_api_key
        self.config = config or OCRProcessorConfig()
        self.preprocessor = ImagePreprocessor()
        self._semaphore = asyncio.Semaphore(self.config.MAX_CONCURRENT_REQUESTS)
        self.executor = concurrent.futures.ThreadPoolExecutor(
            max_workers=self.config.MAX_WORKERS,
            thread_name_prefix="ocr_worker"
        )
        
        logger.info(
            f"OCRProcessor initialized with model {self.config.GEMINI_MODEL}, "
            f"max concurrent requests: {self.config.MAX_CONCURRENT_REQUESTS}"
        )
    
    def __del__(self):
        """Cleanup executor on deletion"""
        if hasattr(self, 'executor'):
            self.executor.shutdown(wait=False)
    
    async def shutdown(self):
        """Gracefully shutdown executor"""
        if hasattr(self, 'executor'):
            self.executor.shutdown(wait=True)
            logger.info("OCRProcessor executor shut down")
    
    def _preprocess_image_sync(self, image: Image.Image) -> Image.Image:
        """
        Synchronous image preprocessing (CPU-bound operation)
        
        Args:
            image: PIL Image
            
        Returns:
            Preprocessed PIL Image
        """
        try:
            processed = self.preprocessor.preprocess_for_ocr(image)
            return Image.fromarray(processed)
        except Exception as e:
            logger.error(f"Error preprocessing image: {e}", exc_info=True)
            raise OCRProcessorError(f"Failed to preprocess image: {e}")
    
    async def _preprocess_image(self, image: Image.Image) -> Image.Image:
        """
        Async wrapper for image preprocessing
        
        Args:
            image: PIL Image
            
        Returns:
            Preprocessed PIL Image
        """
        loop = asyncio.get_event_loop()
        return await loop.run_in_executor(
            self.executor,
            self._preprocess_image_sync,
            image
        )
    
    @staticmethod
    def _image_to_base64(image: Image.Image) -> str:
        """
        Convert PIL Image to base64 string
        
        Args:
            image: PIL Image
            
        Returns:
            Base64 encoded string
        """
        buffered = io.BytesIO()
        image.save(buffered, format="PNG")
        img_bytes = buffered.getvalue()
        return base64.b64encode(img_bytes).decode('utf-8')
    
    async def _call_gemini_vision_api(
        self,
        image: Image.Image,
        attempt: int = 1
    ) -> str:
        """
        Call Gemini Vision API with retry logic
        
        Args:
            image: PIL Image to process
            attempt: Current attempt number
            
        Returns:
            Extracted text
            
        Raises:
            OCRProcessorError: If API call fails after retries
        """
        url = (
            f"https://generativelanguage.googleapis.com/v1beta/models/"
            f"{self.config.GEMINI_MODEL}:generateContent?key={self.gemini_api_key}"
        )
        headers = {'Content-Type': 'application/json'}
        
        # Convert image to base64
        image_base64 = self._image_to_base64(image)
        
        data = {
            "contents": [
                {
                    "role": "user",
                    "parts": [
                        {"text": self.EXTRACTION_PROMPT},
                        {
                            "inline_data": {
                                "mime_type": "image/png",
                                "data": image_base64
                            }
                        }
                    ]
                }
            ]
        }
        
        async with self._semaphore:  # Rate limiting
            try:
                timeout_cfg = aiohttp.ClientTimeout(total=self.config.GEMINI_TIMEOUT)
                async with aiohttp.ClientSession(timeout=timeout_cfg) as session:
                    async with session.post(url, headers=headers, json=data) as resp:
                        resp_json = await resp.json()
                
                if "error" in resp_json:
                    error_msg = resp_json['error'].get('message', str(resp_json['error']))
                    raise OCRProcessorError(f"Gemini Vision API error: {error_msg}")
                
                if "candidates" not in resp_json or not resp_json["candidates"]:
                    raise OCRProcessorError("No candidates in Gemini Vision response")
                
                text = resp_json["candidates"][0]["content"]["parts"][0]["text"]
                
                # Validate minimum text length
                if len(text.strip()) < self.config.MIN_TEXT_LENGTH:
                    raise OCRProcessorError(
                        f"Extracted text too short: {len(text)} chars "
                        f"(minimum: {self.config.MIN_TEXT_LENGTH})"
                    )
                
                return text.strip()
                
            except asyncio.TimeoutError:
                logger.warning(
                    f"Gemini Vision API timeout on attempt {attempt}/{self.config.MAX_RETRIES}"
                )
                if attempt >= self.config.MAX_RETRIES:
                    raise OCRProcessorError(
                        f"Gemini Vision API timeout after {self.config.MAX_RETRIES} attempts"
                    )
                await asyncio.sleep(self.config.RETRY_DELAY * attempt)
                return await self._call_gemini_vision_api(image, attempt + 1)
                
            except aiohttp.ClientError as e:
                logger.warning(
                    f"Gemini Vision API client error on attempt "
                    f"{attempt}/{self.config.MAX_RETRIES}: {e}"
                )
                if attempt >= self.config.MAX_RETRIES:
                    raise OCRProcessorError(
                        f"Gemini Vision API client error after "
                        f"{self.config.MAX_RETRIES} attempts: {e}"
                    )
                await asyncio.sleep(self.config.RETRY_DELAY * attempt)
                return await self._call_gemini_vision_api(image, attempt + 1)
                
            except OCRProcessorError:
                raise
            except Exception as e:
                logger.error(
                    f"Unexpected error calling Gemini Vision API: {e}",
                    exc_info=True
                )
                if attempt >= self.config.MAX_RETRIES:
                    raise OCRProcessorError(f"Gemini Vision API call failed: {e}")
                await asyncio.sleep(self.config.RETRY_DELAY * attempt)
                return await self._call_gemini_vision_api(image, attempt + 1)
    
    async def extract_text_from_image(
        self,
        image: Union[Image.Image, np.ndarray],
        preprocess: bool = True
    ) -> str:
        """
        Extract text from a single image using Gemini Vision API
        
        Args:
            image: PIL Image or numpy array
            preprocess: Whether to preprocess the image
            
        Returns:
            Extracted text
            
        Raises:
            OCRProcessorError: If extraction fails
        """
        try:
            # Convert numpy array to PIL Image
            if isinstance(image, np.ndarray):
                image = Image.fromarray(image)
            elif not isinstance(image, Image.Image):
                raise OCRProcessorError(f"Invalid image type: {type(image)}")
            
            # Preprocess if requested
            if preprocess:
                logger.info("Preprocessing image for OCR")
                processed_image = await self._preprocess_image(image)
            else:
                processed_image = image
            
            # Extract text with Gemini
            logger.info("Extracting text with Gemini Vision API")
            text = await self._call_gemini_vision_api(processed_image)
            
            logger.info(f"Successfully extracted {len(text)} characters")
            return text
            
        except OCRProcessorError:
            raise
        except Exception as e:
            logger.error(f"Error extracting text from image: {e}", exc_info=True)
            raise OCRProcessorError(f"Failed to extract text: {e}")
    
