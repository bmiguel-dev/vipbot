"""
Camada Core: Carrega e valida todas as variáveis de ambiente da aplicação.
Falha imediatamente no boot se alguma variável obrigatória estiver ausente.
"""

from functools import lru_cache
from pydantic_settings import BaseSettings, SettingsConfigDict


class Settings(BaseSettings):
    ENVIRONMENT: str = "development"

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

    model_config = SettingsConfigDict(
        env_file=".env",
        env_file_encoding="utf-8",
        extra="ignore",
    )

    @property
    def is_mp_mock_mode(self) -> bool:
        """Ativa simulação automática enquanto você não tiver conta real no Mercado Pago."""
        return self.MERCADO_PAGO_ACCESS_TOKEN.startswith("TEST-EXEMPLO")


@lru_cache
def get_settings() -> Settings:
    return Settings()