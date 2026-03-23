import asyncpg
import logging
from contextlib import asynccontextmanager
from typing import List, Optional, Dict, Any
from datetime import datetime, date
from decimal import Decimal
from fastapi import HTTPException
import os

# Configure logging
logging.basicConfig(
    level=logging.INFO,
    format='%(asctime)s - %(name)s - %(levelname)s - %(message)s'
)
logger = logging.getLogger(__name__)


class DatabaseConfig:
    """Database configuration from environment variables with validation"""
    
    def __init__(self):
        self.host = self._get_required_env('DB_HOST')
        self.port = int(self._get_required_env('DB_PORT', '5432'))
        self.database = self._get_required_env('DB_NAME')
        self.user = self._get_required_env('DB_USER')
        self.password = self._get_required_env('DB_PASSWORD')

        self.min_pool_size = int(os.getenv('DB_MIN_POOL_SIZE', '5'))
        self.max_pool_size = int(os.getenv('DB_MAX_POOL_SIZE', '20'))
        self.command_timeout = int(os.getenv('DB_COMMAND_TIMEOUT', '60'))
    
    @staticmethod
    def _get_required_env(key: str, default: Optional[str] = None) -> str:
        """Get required environment variable or raise error"""
        value = os.getenv(key, default)
        if value is None:
            raise ValueError(f"Required environment variable {key} is not set")
        return value
    
    def get_dsn(self) -> str:
        """Get PostgreSQL DSN connection string"""
        return f"postgresql://{self.user}:{self.password}@{self.host}:{self.port}/{self.database}"


class DatabaseManager:
    """Async database manager with connection pooling"""
    
    def __init__(self, config: DatabaseConfig):
        self.config = config
        self.pool: Optional[asyncpg.Pool] = None
    
    async def initialize(self):
        """Initialize connection pool"""
        try:
            self.pool = await asyncpg.create_pool(
                host=self.config.host,
                port=self.config.port,
                database=self.config.database,
                user=self.config.user,
                password=self.config.password,
                min_size=self.config.min_pool_size,
                max_size=self.config.max_pool_size,
                command_timeout=self.config.command_timeout,
            )
            logger.info("Database connection pool initialized successfully")
        except Exception as e:
            logger.error(f"Failed to initialize database pool: {e}")
            raise
    
    async def close(self):
        """Close connection pool"""
        if self.pool:
            await self.pool.close()
            logger.info("Database connection pool closed")
    
    @asynccontextmanager
    async def get_connection(self):
        """Context manager for database connections"""
        if not self.pool:
            raise RuntimeError("Database pool not initialized. Call initialize() first.")
        
        conn = await self.pool.acquire()
        try:
            yield conn
        finally:
            await self.pool.release(conn)


    async def check_user_exists(self, email: str) -> bool:
        """Check if user exists in database"""
        try:
            async with self.get_connection() as conn:
                result = await conn.fetchval(
                    'SELECT EXISTS(SELECT 1 FROM users WHERE email = $1)',
                    email
                )
                return result
        except Exception as e:
            logger.error(f"Error checking user existence: {e}")
            return False
    
    @staticmethod
    def parse_date(date_value: Optional[str]) -> Optional[date]:
        """Parse date string with multiple format support"""
        if not date_value:
            return None
        
        date_formats = ['%Y-%m-%d', '%d/%m/%Y', '%d-%m-%Y', '%Y/%m/%d']
        
        for fmt in date_formats:
            try:
                return datetime.strptime(date_value, fmt).date()
            except ValueError:
                continue
        
        logger.warning(f"Could not parse date: {date_value}")
        return None
    
    @staticmethod
    def parse_decimal(field) -> Optional[Decimal]:
        """Parse decimal value from InvoiceField"""
        # Handle None
        if field is None:
            return None
        
        # Extract value from InvoiceField
        if hasattr(field, 'value'):
            value = field.value

        # Handle direct string/number
        else:
            value = field
        
        # Check if value is empty
        if value is None or value == '':
            return None
        
        # Remove currency symbols, spaces, and normalize decimal separator
        clean_value = str(value).replace('$', '').replace('€', '').replace('£', '').replace(' ', '').replace(',', '.')
                
        return Decimal(clean_value) if clean_value and clean_value not in ('.', '-', '-.') else None
            

    @staticmethod
    def extract_value(field: Dict[str, Any]) -> Optional[str]:
        """Safely extract value from field dictionary"""
        if not field:
            return None
        return field.value

    
    async def insert_invoice(self, invoice, client_email: str) -> int:
        """Insert a single invoice into database with transaction"""
        try:
            async with self.get_connection() as conn:
                async with conn.transaction():
                    date_facture = self.parse_date(self.extract_value(invoice.date_facture))
                    
                    insert_query = """
                    INSERT INTO factures (
                        fournisseur,
                        date_facture,
                        numero_facture,
                        sous_total,
                        tps,
                        tvq,
                        total,
                        devise,
                        categorie_comptable,
                        methode_de_payement,
                        dernier_4_chif_num_carte,
                        client_email
                    ) VALUES (
                        $1, $2, $3, $4, $5, $6, $7, $8, $9, $10, $11, $12
                    ) RETURNING id;
                    """
                    
                    values = (
                        self.extract_value(invoice.fournisseur),
                        date_facture,
                        self.extract_value(invoice.numero_facture),
                        self.parse_decimal(invoice.sous_total),
                        self.parse_decimal(invoice.tps),
                        self.parse_decimal(invoice.tvq),
                        self.parse_decimal(invoice.total),
                        self.extract_value(invoice.devise),
                        self.extract_value(invoice.categorie_comptable),
                        self.extract_value(invoice.methode_de_payement),
                        self.extract_value(invoice.dernier_4_chif_num_carte),
                        client_email,  # Add client_email
                    )
                    
                    invoice_id = await conn.fetchval(insert_query, *values)
                    logger.info(f"Successfully inserted invoice with ID: {invoice_id} for client: {client_email}")
                    
                    return invoice_id
                    
        except asyncpg.PostgresError as e:
            logger.error(f"Database error inserting invoice: {e}")
            raise HTTPException(
                status_code=500,
                detail=f"Erreur de base de données: {str(e)}"
            )
        except Exception as e:
            logger.error(f"Unexpected error inserting invoice: {e}")
            raise HTTPException(
                status_code=500,
                detail=f"Erreur lors de l'insertion: {str(e)}"
            )
    
    async def insert_invoices_batch(self, invoices: List, client_email: str) -> List[int]:
        """Insert multiple invoices efficiently with transaction"""
        if not invoices:
            return []
        
        try:
            async with self.get_connection() as conn:
                async with conn.transaction():
                    insert_query = """
                    INSERT INTO factures (
                        fournisseur,
                        date_facture,
                        numero_facture,
                        sous_total,
                        tps,
                        tvq,
                        total,
                        devise,
                        categorie_comptable,
                        methode_de_payement,
                        dernier_4_chif_num_carte,
                        client_email
                    ) VALUES (
                        $1, $2, $3, $4, $5, $6, $7, $8, $9, $10, $11, $12
                    ) RETURNING id;
                    """
                    
                    invoice_ids = []
                    for invoice in invoices:
                        date_facture = self.parse_date(self.extract_value(invoice.date_facture))
                        
                        values = (
                            self.extract_value(invoice.fournisseur),
                            date_facture,
                            self.extract_value(invoice.numero_facture),
                            self.parse_decimal(invoice.sous_total),
                            self.parse_decimal(invoice.tps),
                            self.parse_decimal(invoice.tvq),
                            self.parse_decimal(invoice.total),
                            self.extract_value(invoice.devise),
                            self.extract_value(invoice.categorie_comptable),
                            self.extract_value(invoice.methode_de_payement),
                            self.extract_value(invoice.dernier_4_chif_num_carte),
                            client_email,  # Add client_email
                        )
                        
                        invoice_id = await conn.fetchval(insert_query, *values)
                        invoice_ids.append(invoice_id)
                    
                    logger.info(f"Successfully inserted {len(invoice_ids)} invoices for client: {client_email}")
                    return invoice_ids
                    
        except asyncpg.PostgresError as e:
            logger.error(f"Database error in batch insert: {e}")
            raise HTTPException(
                status_code=500,
                detail=f"Erreur de base de données lors de l'insertion en lot: {str(e)}"
            )
        except Exception as e:
            logger.error(f"Unexpected error in batch insert: {e}")
            raise HTTPException(
                status_code=500,
                detail=f"Erreur lors de l'insertion en lot: {str(e)}"
            )
    
    async def health_check(self) -> bool:
        """Check database connection health"""
        try:
            async with self.get_connection() as conn:
                await conn.fetchval('SELECT 1')
            return True
        except Exception as e:
            logger.error(f"Health check failed: {e}")
            return False
