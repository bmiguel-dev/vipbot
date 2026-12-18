"""
Camada Core: Carrega e valida todas as variáveis de ambiente da aplicação.
Falha imediatamente no boot se alguma variável obrigatória estiver ausente.
"""

from functools import lru_cache
from pydantic_settings import BaseSettings, SettingsConfigDict


class Settings(BaseSettings):
    ENVIRONMENT: str = "development"
    TIMEZONE: str = "America/Sao_Paulo"

    # Telegram
    BOT_TOKEN: str
    WEBHOOK_URL: str = ""
    WEBHOOK_SECRET: str = "segredo_webhook_telegram"
    VIP_GROUP_ID: int = -1001234567890

    # Infraestrutura
    DATABASE_URL: str
    REDIS_URL: str = "redis://localhost:6379/0"

    # Mercado Pago
    MERCADO_PAGO_ACCESS_TOKEN: str = "TEST-EXEMPLO-TOKEN-MERCADO-PAGO"
    MERCADO_PAGO_WEBHOOK_SECRET: str = "segredo_mp"

    # Google Sheets
    GOOGLE_SHEETS_SPREADSHEET_ID: str = ""
    GOOGLE_SHEETS_CREDENTIALS_PATH: str = ""
    GOOGLE_SHEETS_CREDENTIALS_JSON: str = ""
    GOOGLE_SHEETS_SYNC_INTERVAL_SECONDS: int = 25
    GOOGLE_SHEETS_TAB_LOG_DIAS: str = "log_dias"
    GOOGLE_SHEETS_TAB_LOG_MES: str = "log_mes"
    GOOGLE_SHEETS_TAB_TRANSACOES: str = "transacoes"
    GOOGLE_SHEETS_TAB_CLIENTES: str = "clientes"
    GOOGLE_SHEETS_TAB_METRICAS_TOTAL: str = "metricas_total"

    model_config = SettingsConfigDict(
        env_file=".env",
        env_file_encoding="utf-8",
        extra="ignore",
    )

    @property
    def is_mp_mock_mode(self) -> bool:
        """Ativa simulação automática enquanto você não tiver conta real no Mercado Pago."""
        return self.MERCADO_PAGO_ACCESS_TOKEN.startswith("TEST-EXEMPLO")

    @property
    def is_sheets_enabled(self) -> bool:
        """Habilita a sincronização apenas quando ID da planilha e credenciais estiverem definidos."""
        return bool(
            self.GOOGLE_SHEETS_SPREADSHEET_ID.strip()
            and (
                self.GOOGLE_SHEETS_CREDENTIALS_JSON.strip()
                or self.GOOGLE_SHEETS_CREDENTIALS_PATH.strip()
            )
        )


@lru_cache
def get_settings() -> Settings:
    return Settings()