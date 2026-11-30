import logging
import os
import re
from contextlib import asynccontextmanager
from datetime import date, datetime
from decimal import Decimal, InvalidOperation
from typing import Optional

import asyncpg
from fastapi import HTTPException

logger = logging.getLogger(__name__)

DATE_FORMATS = ("%Y-%m-%d", "%d/%m/%Y", "%d-%m-%Y", "%Y/%m/%d")

INSERT_INVOICE = """
INSERT INTO factures (
    fournisseur, date_facture, numero_facture, sous_total, tps, tvq, total,
    devise, categorie_comptable, methode_de_payement, dernier_4_chif_num_carte, client_email
) VALUES ($1, $2, $3, $4, $5, $6, $7, $8, $9, $10, $11, $12)
RETURNING id;
"""


class DatabaseConfig:
    def __init__(self):
        self.host = self._required("DB_HOST")
        self.port = int(os.getenv("DB_PORT", "5432"))
        self.database = self._required("DB_NAME")
        self.user = self._required("DB_USER")
        self.password = self._required("DB_PASSWORD")
        self.min_pool_size = int(os.getenv("DB_MIN_POOL_SIZE", "5"))
        self.max_pool_size = int(os.getenv("DB_MAX_POOL_SIZE", "20"))
        self.command_timeout = int(os.getenv("DB_COMMAND_TIMEOUT", "60"))

    @staticmethod
    def _required(key: str) -> str:
        value = os.getenv(key)
        if value is None:
            raise ValueError(f"Required environment variable {key} is not set")
        return value


def parse_date(value: Optional[str]) -> Optional[date]:
    for fmt in DATE_FORMATS:
        try:
            return datetime.strptime(value, fmt).date()
        except (TypeError, ValueError):
            continue
    if value:
        logger.warning("Could not parse date: %s", value)
    return None


def parse_decimal(value: Optional[str]) -> Optional[Decimal]:
    """'1 234,56 $' / '1,234.56' / '12.50' -> Decimal; None if unparseable."""
    s = re.sub(r"[^\d,.\-]", "", value or "")
    if "," in s and "." in s:           # the last separator is the decimal one
        s = s.replace(",", "") if s.rfind(".") > s.rfind(",") else s.replace(".", "").replace(",", ".")
    else:
        s = s.replace(",", ".")
    try:
        return Decimal(s) if s.strip(".-") else None
    except InvalidOperation:
        logger.warning("Could not parse amount: %s", value)
        return None


class DatabaseManager:
    def __init__(self, config: DatabaseConfig):
        self.config = config
        self.pool: Optional[asyncpg.Pool] = None

    async def initialize(self):
        c = self.config
        self.pool = await asyncpg.create_pool(
            host=c.host, port=c.port, database=c.database, user=c.user, password=c.password,
            min_size=c.min_pool_size, max_size=c.max_pool_size, command_timeout=c.command_timeout,
        )
        logger.info("Database pool initialized")

    async def close(self):
        if self.pool:
            await self.pool.close()

    @asynccontextmanager
    async def get_connection(self):
        if not self.pool:
            raise RuntimeError("Database pool not initialized")
        async with self.pool.acquire() as conn:
            yield conn

    async def insert_invoices_batch(self, invoices: list, client_email: str) -> list[int]:
        rows = [
            (
                inv.fournisseur.value,
                parse_date(inv.date_facture.value),
                inv.numero_facture.value,
                parse_decimal(inv.sous_total.value),
                parse_decimal(inv.tps.value),
                parse_decimal(inv.tvq.value),
                parse_decimal(inv.total.value),
                inv.devise.value,
                inv.categorie_comptable.value,
                inv.methode_de_payement.value,
                inv.dernier_4_chif_num_carte.value,
                client_email,
            )
            for inv in invoices
        ]
        try:
            async with self.get_connection() as conn, conn.transaction():
                ids = [await conn.fetchval(INSERT_INVOICE, *row) for row in rows]
        except asyncpg.PostgresError as e:
            logger.error("Batch insert failed: %s", e)
            raise HTTPException(500, f"Erreur de base de données: {e}")
        logger.info("Inserted %d invoices for %s", len(ids), client_email)
        return ids

    async def health_check(self) -> bool:
        try:
            async with self.get_connection() as conn:
                await conn.fetchval("SELECT 1")
            return True
        except Exception as e:
            logger.error("Health check failed: %s", e)
            return False
