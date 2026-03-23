from typing import Optional, Dict, Any, List
from dataclasses import dataclass
import asyncio
import aiohttp
import logging
import json
from pydantic import BaseModel, Field, validator

logger = logging.getLogger(__name__)


class InvoiceField(BaseModel):
    """Single invoice field with confidence score"""
    value: str = Field(..., description="Extracted field value")
    confidence: float = Field(..., ge=0.0, le=1.0, description="Confidence score")
    
    @validator('value', pre=True)
    def clean_value(cls, v):
        """Clean and normalize value"""
        if v is None:
            return ""
        return str(v).strip()


@dataclass
class LLMExtractorConfig:
    """Configuration for LLM extractor"""
    GEMINI_MODEL = "gemini-2.5-flash"
    GEMINI_TIMEOUT = 60
    MAX_RETRIES = 3
    RETRY_DELAY = 2
    TEMPERATURE = 0.1
    MAX_CONCURRENT_REQUESTS = 5


class LLMExtractorError(Exception):
    """Base exception for LLM extractor errors"""
    pass


class LLMExtractor:
    """
    LLM extractor using Gemini API
    Extracts structured invoice data from OCR text
    """
    
    EXTRACTION_PROMPT = """
Tu es un expert en extraction de données de factures canadiennes avec une connaissance approfondie des catégories IGRF (Impôt Général sur le Revenu des Frais).

TEXTE DE LA FACTURE:
{text}

INSTRUCTIONS:
Extrais les champs suivants de la facture. Si un champ n'est pas trouvé, réponds avec null.

1. **Nom du fournisseur**: Le nom complet de l'entreprise qui émet la facture
2. **Date de la facture**: Au format YYYY-MM-DD si possible
3. **Numéro de facture**: L'identifiant unique de la facture
4. **Sous-total**: Le montant avant taxes (en tant que STRING, par exemple "100.50")
5. **TPS**: La taxe TPS à 5% (en tant que STRING, par exemple "5.03")
6. **TVQ**: La taxe TVQ à 9.975% (en tant que STRING, par exemple "10.02")
7. **Total**: Le montant total incluant les taxes (en tant que STRING, par exemple "115.55")
8. **Devise**: La devise utilisée (généralement CAD)
9. **Catégorie comptable (IGRF)**: Détermine le code IGRF approprié selon le type de dépense et les produits/services achetés:

   **CATÉGORIES IGRF CANADIENNES:**
   
   • **9224** - Carburant / essence
     Fournisseurs: Shell, Petro-Canada, Ultramar, Esso
     Mots-clés: fuel, gas, diesel, essence, carburant
     Taxable: Oui (TPS/TVQ)
   
   • **8960** - Réparation / entretien véhicule
     Fournisseurs: Canadian Tire, Midas, Garage, Mécanique
     Mots-clés: maintenance, repair, oil change, brake, tire, entretien, réparation
     Taxable: Oui (TPS/TVQ)
   
   • **8740** - Télécommunication
     Fournisseurs: Bell, Fido, Rogers, Telus, Videotron
     Mots-clés: mobile, plan, internet, phone, téléphone
     Taxable: Oui (TPS/TVQ)
   
   • **8810** - Fournitures de bureau
     Fournisseurs: Amazon, Staples, Bureau en Gros, Dollarama
     Mots-clés: paper, toner, office, supplies, fournitures, papier
     Taxable: Oui (TPS/TVQ)
   
   • **8523** - Repas / restauration (50% déductible)
     Fournisseurs: McDonald's, IGA, Adonis, Tim Hortons, restaurants, cafés, épiceries
     Mots-clés: restaurant, meal, food, lunch, dinner, café, repas
     Taxable: Oui (TPS/TVQ)
   
   • **8690** - Assurance / SAAQ
     Fournisseurs: Intact, Aviva, SAAQ, Desjardins Assurances
     Mots-clés: policy, insurance, premium, assurance
     Taxable: Non
   
   • **8520** - Publicité / marketing
     Fournisseurs: Meta, Google Ads, Facebook, Canva, agences marketing
     Mots-clés: ad, advertising, publicité, sponsor, marketing, promotion
     Taxable: Oui (TPS/TVQ)
   
   • **9200** - Location véhicule / transport
     Fournisseurs: Location d'auto Globe, U-Haul, Enterprise, Budget
     Mots-clés: rental, location, car rental, transport
     Taxable: Oui (TPS/TVQ)
   
   • **9230** - Logiciels / informatique
     Fournisseurs: Microsoft, Adobe, Google, Apple, SAP
     Mots-clés: licence, subscription, software, cloud, SaaS, logiciel
     Taxable: Oui (TPS/TVQ)
   
   • **8710** - Banque / frais financiers / intérêts
     Fournisseurs: RBC, Desjardins, Scotiabank, TD, BMO
     Mots-clés: fees, service charge, interest, overdraft, frais bancaires
     Taxable: Non
   
   • **8910** - Loyer / entrepôt
     Fournisseurs: Propriétaire, bail commercial, location commerciale
     Mots-clés: rent, lease, loyer, location locaux
     Taxable: Oui (TPS/TVQ)
   
   • **8360** - Services professionnels
     Fournisseurs: Comptable, avocat, consultant, CPA, notaire
     Mots-clés: consulting, service, professional, comptable, avocat
     Taxable: Oui (TPS/TVQ)
   
   • **9999** - Autres / non catégorisé
     Utiliser seulement si aucune autre catégorie ne correspond
     Taxable: Variable

   **IMPORTANT**: Analyse attentivement le nom du fournisseur, les produits/services mentionnés et les mots-clés présents dans la facture pour déterminer la catégorie IGRF la plus appropriée.

10. **methode de payement**: debit/credit/visa/mastercard/AmericanExpress/Cash
11. **dernier 4 chif numero carte**: dernier 4 chiffres de carte/compte si disponible

IMPORTANT: Tous les montants doivent être des STRINGS, pas des nombres.

RÉPONDS UNIQUEMENT avec un objet JSON valide dans ce format exact:
{{
  "fournisseur": {{"value": "nom ou null", "confidence": 0.95, "found": true}},
  "date_facture": {{"value": "2025-01-15", "confidence": 0.90, "found": true}},
  "numero_facture": {{"value": "INV-12345", "confidence": 0.85, "found": true}},
  "sous_total": {{"value": "100.50", "confidence": 0.95, "found": true}},
  "tps": {{"value": "5.03", "confidence": 0.90, "found": true}},
  "tvq": {{"value": "9.975", "confidence": 0.90, "found": true}},
  "total": {{"value": "115.55", "confidence": 0.95, "found": true}},
  "devise": {{"value": "CAD", "confidence": 0.80, "found": true}},
  "categorie_comptable": {{"value": "8810", "confidence": 0.85, "found": true}},
  "methode_de_payement": {{"value": "VISA", "confidence": 1, "found": true}},
  "dernier_4_chif_num_carte": {{"value": "3354", "confidence": 1, "found": true}}
}}

Le champ "confidence" indique ta confiance dans l'extraction (0.0 = aucune confiance, 1.0 = totalement certain).
Le champ "found" indique si l'information a été trouvée dans le document.
Si un champ n'est pas trouvé, utilise: {{"value": null, "confidence": 0.0, "found": false}}
"""
    
    def __init__(
        self,
        gemini_api_key: str,
        config: Optional[LLMExtractorConfig] = None
    ):
        """
        Initialize LLM extractor
        
        Args:
            gemini_api_key: Google Gemini API key
            config: Configuration object (uses defaults if None)
        """
        if not gemini_api_key:
            raise ValueError("Gemini API key is required")
        
        self.gemini_api_key = gemini_api_key
        self.config = config or LLMExtractorConfig()
        self._semaphore = asyncio.Semaphore(self.config.MAX_CONCURRENT_REQUESTS)
        
    
    def _clean_json_response(self, text: str) -> str:
        """
        Clean JSON response from markdown code blocks and extra text
        
        Args:
            text: Raw response text
            
        Returns:
            Clean JSON string
        """
        # Remove markdown code blocks
        text = text.strip()
        if text.startswith("```json"):
            text = text[7:]
        elif text.startswith("```"):
            text = text[3:]
        
        if text.endswith("```"):
            text = text[:-3]
        
        text = text.strip()
        
        # Find JSON object boundaries
        start = text.find('{')
        end = text.rfind('}')
        
        if start != -1 and end != -1 and end > start:
            text = text[start:end+1]
        
        return text
    
    def _validate_invoice_data(self, data: Dict[str, Any]) -> Dict[str, InvoiceField]:
        """
        Validate and convert raw JSON data to InvoiceField objects
        
        Args:
            data: Raw dictionary from API
            
        Returns:
            Dictionary of InvoiceField objects
            
        Raises:
            LLMExtractorError: If validation fails
        """
        required_fields = [
            'fournisseur', 'date_facture', 'numero_facture',
            'sous_total', 'tps', 'tvq', 'total', 'devise',
            'categorie_comptable', 'methode_de_payement', 'dernier_4_chif_num_carte'
        ]
        
        validated = {}
        
        for field in required_fields:
            if field not in data:
                logger.warning(f"Missing field in response: {field}")
                validated[field] = InvoiceField(value="", confidence=0.0)
                continue
            
            field_data = data[field]
            
            # Handle different response formats
            if isinstance(field_data, dict):
                try:
                    validated[field] = InvoiceField(**field_data)
                except Exception as e:
                    logger.warning(f"Invalid field data for {field}: {e}")
                    validated[field] = InvoiceField(value="", confidence=0.0)
            else:
                # If field is just a string value, set confidence to 0.5
                validated[field] = InvoiceField(value=str(field_data), confidence=0.5)
        
        return validated
    
    async def _call_gemini_api(
        self,
        prompt: str,
        attempt: int = 1
    ) -> str:
        """
        Call Gemini API with retry logic
        
        Args:
            prompt: Prompt to send
            attempt: Current attempt number
            
        Returns:
            Response text
            
        Raises:
            LLMExtractorError: If API call fails after retries
        """
        url = (
            f"https://generativelanguage.googleapis.com/v1beta/models/"
            f"{self.config.GEMINI_MODEL}:generateContent?key={self.gemini_api_key}"
        )
        headers = {'Content-Type': 'application/json'}
        
        data = {
            "contents": [
                {
                    "role": "user",
                    "parts": [{"text": prompt}]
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
                    raise LLMExtractorError(f"Gemini API error: {error_msg}")
                
                if "candidates" not in resp_json or not resp_json["candidates"]:
                    raise LLMExtractorError("No candidates in Gemini response")
                
                return resp_json["candidates"][0]["content"]["parts"][0]["text"]
                
            except asyncio.TimeoutError:
                logger.warning(
                    f"Gemini API timeout on attempt {attempt}/{self.config.MAX_RETRIES}"
                )
                if attempt >= self.config.MAX_RETRIES:
                    raise LLMExtractorError(
                        f"Gemini API timeout after {self.config.MAX_RETRIES} attempts"
                    )
                await asyncio.sleep(self.config.RETRY_DELAY * attempt)
                return await self._call_gemini_api(prompt, attempt + 1)
                
            except aiohttp.ClientError as e:
                logger.warning(
                    f"Gemini API client error on attempt {attempt}/{self.config.MAX_RETRIES}: {e}"
                )
                if attempt >= self.config.MAX_RETRIES:
                    raise LLMExtractorError(
                        f"Gemini API client error after {self.config.MAX_RETRIES} attempts: {e}"
                    )
                await asyncio.sleep(self.config.RETRY_DELAY * attempt)
                return await self._call_gemini_api(prompt, attempt + 1)
                
            except Exception as e:
                logger.error(f"Unexpected error calling Gemini API: {e}", exc_info=True)
                if attempt >= self.config.MAX_RETRIES:
                    raise LLMExtractorError(f"Gemini API call failed: {e}")
                await asyncio.sleep(self.config.RETRY_DELAY * attempt)
                return await self._call_gemini_api(prompt, attempt + 1)
            
    async def extract_invoice_data(
        self,
        text: str
    ) -> Dict[str, InvoiceField]:
        """
        Extract structured invoice data from OCR text
        
        Args:
            text: OCR extracted text from single invoice
            
        Returns:
            Dictionary of InvoiceField objects with extracted data
            
        Raises:
            LLMExtractorError: If extraction fails
        """
        try:
            if not text or len(text.strip()) < 50:
                raise LLMExtractorError(
                    f"Text too short for extraction: {len(text)} chars"
                )
            
            logger.info(f"Extracting invoice data from {len(text)} characters")
            
            # Format prompt with text
            prompt = self.EXTRACTION_PROMPT.format(text=text)
            
            # Call Gemini API
            raw_response = await self._call_gemini_api(prompt)
            
            # Clean JSON response
            cleaned_json = self._clean_json_response(raw_response)
            
            # Parse JSON
            try:
                parsed_data = json.loads(cleaned_json)
            except json.JSONDecodeError as e:
                logger.error(f"Failed to parse JSON response: {e}")
                logger.error(f"Raw response: {raw_response}")
                logger.error(f"Cleaned JSON: {cleaned_json}")
                raise LLMExtractorError(f"Invalid JSON response from Gemini: {e}")
            
            # Validate and convert to InvoiceField objects
            validated_data = self._validate_invoice_data(parsed_data)
            
            return validated_data
            
        except LLMExtractorError:
            raise
        except Exception as e:
            logger.error(f"Error extracting invoice data: {e}", exc_info=True)
            raise LLMExtractorError(f"Failed to extract invoice data: {e}")
    
