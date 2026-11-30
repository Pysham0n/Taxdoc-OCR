"""Invoice field extraction: OCR Markdown."""
import asyncio
import logging
import re
from typing import Optional

from langchain_core.prompts import ChatPromptTemplate
from langchain_openrouter import ChatOpenRouter
from pydantic import BaseModel, Field, field_validator

from config import Settings

logger = logging.getLogger(__name__)

SYSTEM_PROMPT = """Tu extrais les données d'une facture/reçu canadien (Québec) depuis un texte OCR Markdown.

Règles:
- Champ absent ou illisible: value=null, confidence=0. N'invente rien.
- confidence (0-1) = certitude que la valeur est correcte.
- Montants: décimal avec point, sans symbole ni séparateur de milliers ("1234.50").
- Date: YYYY-MM-DD. Devise: code ISO (CAD si $ au Canada).
- TPS (GST, 5%) et TVQ (QST, 9.975%): montants imprimés uniquement.
- methode_de_payement: DEBIT, CREDIT, VISA, MASTERCARD, AMEX ou CASH.
- categorie_comptable: code IGRF selon fournisseur et articles:
        9224 carburant (Shell, Petro-Canada, Ultramar, Esso)
        8960 entretien/réparation véhicule (Canadian Tire, Midas, garage)
        8740 télécom (Bell, Fido, Rogers, Telus, Vidéotron)
        8810 fournitures de bureau (Staples, Bureau en Gros, Amazon, Dollarama)
        8523 repas/restaurant/épicerie (Tim Hortons, McDonald's, IGA, Adonis)
        8690 assurance/SAAQ (Intact, Aviva, Desjardins Assurances)
        8520 publicité/marketing (Meta, Google Ads, Canva)
        9200 location véhicule/transport (Enterprise, Budget, U-Haul)
        9230 logiciels/informatique (Microsoft, Adobe, Apple, SaaS)
        8710 frais bancaires/intérêts (RBC, Desjardins, TD, BMO, Scotiabank)
        8910 loyer/entrepôt
        8360 services professionnels (comptable, avocat, notaire, consultant)
        9999 autre, seulement si rien ne correspond"""

PROMPT = ChatPromptTemplate.from_messages(
    [("system", SYSTEM_PROMPT), ("human", "<document>\n{text}\n</document>")]
)

AMOUNT_FIELDS = ("sous_total", "tps", "tvq", "total")


def build_chat_model(settings: Settings) -> ChatOpenRouter:
    return ChatOpenRouter(
        model=settings.llm_model,
        api_key=settings.openrouter_api_key,
        temperature=0,
        timeout=settings.llm_timeout,
        max_retries=3,
        app_title="Taxdoc OCR",
    )


class InvoiceField(BaseModel):
    """Field as exchanged with the frontend and the database layer."""
    value: str = ""
    confidence: float = Field(0.0, ge=0.0, le=1.0)

    @field_validator("value", mode="before")
    @classmethod
    def _clean(cls, v):
        return "" if v is None else str(v).strip()


class _LLMField(BaseModel):
    value: Optional[str]
    confidence: float


class _Invoice(BaseModel):
    """Champs extraits de la facture."""
    fournisseur: _LLMField = Field(description="Entreprise émettrice")
    date_facture: _LLMField = Field(description="YYYY-MM-DD")
    numero_facture: _LLMField = Field(description="Numéro de facture/transaction")
    sous_total: _LLMField = Field(description="Montant avant taxes")
    tps: _LLMField
    tvq: _LLMField
    total: _LLMField = Field(description="Montant total payé")
    devise: _LLMField
    categorie_comptable: _LLMField = Field(description="Code IGRF")
    methode_de_payement: _LLMField
    dernier_4_chif_num_carte: _LLMField = Field(description="4 derniers chiffres de la carte")


INVOICE_FIELDS = tuple(_Invoice.model_fields)


def _amount(value: str) -> Optional[float]:
    try:
        return float(re.sub(r"[^\d.\-]", "", value.replace(",", "."))) if value else None
    except ValueError:
        return None


def _cross_check(fields: dict[str, InvoiceField]) -> None:
    """Flag amounts for review when sous_total + taxes != total."""
    st, tps, tvq, total = (_amount(fields[k].value) for k in AMOUNT_FIELDS)
    if st is None or total is None:
        return
    if abs(st + (tps or 0) + (tvq or 0) - total) > max(0.05, total * 0.005):
        for k in AMOUNT_FIELDS:
            fields[k].confidence = min(fields[k].confidence, 0.5)


class LLMExtractor:
    def __init__(self, llm: ChatOpenRouter, settings: Settings):
        self.chain = (PROMPT | llm.with_structured_output(_Invoice, method="json_schema")).with_config(
            run_name="invoice_extraction"
        )
        self._sem = asyncio.Semaphore(settings.llm_max_concurrency)

    async def extract_invoice_data(
        self, text: str, ocr_confidence: Optional[float] = None
    ) -> dict[str, InvoiceField]:
        if len(text.strip()) < 10:
            raise ValueError("Texte OCR insuffisant pour l'extraction")

        async with self._sem:
            result: _Invoice = await self.chain.ainvoke({"text": text})

        # OCR certainty caps field certainty: unreadable text can't yield sure values.
        cap = ocr_confidence if ocr_confidence is not None else 1.0
        fields = {
            name: InvoiceField(
                value=f.value,
                confidence=0.0 if f.value is None else max(0.0, min(f.confidence, cap, 1.0)),
            )
            for name, f in result
        }
        _cross_check(fields)
        return fields
