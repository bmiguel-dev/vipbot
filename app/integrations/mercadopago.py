"""
Camada de Integração: Isola toda comunicação HTTP com a API do Mercado Pago.
- Se `MERCADO_PAGO_ACCESS_TOKEN` for o token de exemplo (`TEST-EXEMPLO...`),
  opera em Modo Simulador para permitir testes completos sem conta criada.
- Quando você colocar um token real (`APP_USR-...`), chama a API oficial Checkout Pro.
"""

import uuid
from dataclasses import dataclass
from typing import Optional
import httpx
from app.core.config import Settings
from app.domain.models import Plano
import hashlib
import hmac
from urllib.parse import quote

@dataclass
class StatusPagamentoMP:
    aprovado: bool
    status_detalhe: str
    email_pagador: Optional[str] = None


class MercadoPagoGateway:
    BASE_URL = "https://api.mercadopago.com"

    def __init__(self, settings: Settings, http_client: httpx.AsyncClient) -> None:
        self.settings = settings
        self.http_client = http_client

    async def criar_checkout(
        self, id_telegram: int, nome_cliente: str, plano: Plano
    ) -> tuple[str, str]:
        """
        Cria uma preferência de pagamento e retorna `(codigo_pagamento, link_checkout)`.
        """
        codigo_referencia = f"VIP-{id_telegram}-{uuid.uuid4().hex[:8].upper()}"

        if self.settings.is_mp_mock_mode:
            # Link de exemplo funcional para testes locais sem conta Mercado Pago
            link_exemplo = (
                f"https://www.mercadopago.com.br/checkout/v1/redirect"
                f"?pref_id={codigo_referencia}"
            )
            return codigo_referencia, link_exemplo

        headers = {
            "Authorization": f"Bearer {self.settings.MERCADO_PAGO_ACCESS_TOKEN}",
            "Content-Type": "application/json",
            "X-Idempotency-Key": codigo_referencia,
        }
        payload = {
            "items": [
                {
                    "id": str(plano.id),
                    "title": f"Assinatura VIP - Plano {plano.nome}",
                    "description": plano.descricao,
                    "quantity": 1,
                    "currency_id": "BRL",
                    "unit_price": float(plano.valor),
                }
            ],
            "external_reference": codigo_referencia,
            "metadata": {
                "id_telegram": id_telegram,
                "plano_id": plano.id,
                "cliente_nome": nome_cliente,
            },
        }

        resp = await self.http_client.post(
            f"{self.BASE_URL}/checkout/preferences",
            json=payload,
            headers=headers,
        )
        resp.raise_for_status()
        data = resp.json()
        return codigo_referencia, data["init_point"]

    async def consultar_pagamento(
        self, codigo_pagamento: str, simular_falha: bool = False
    ) -> StatusPagamentoMP:
        """
        Consulta o status real do pagamento pelo `external_reference` no Mercado Pago.
        Em modo exemplo, permite testar tanto o caminho de aprovação quanto o de falha.
        """
        if self.settings.is_mp_mock_mode:
            if simular_falha:
                return StatusPagamentoMP(
                    aprovado=False,
                    status_detalhe="rejected (Simulação de saldo insuficiente / PIX expirado)",
                )
            return StatusPagamentoMP(
                aprovado=True,
                status_detalhe="approved",
                email_pagador=f"cliente_{codigo_pagamento.lower()}@exemplo.com",
            )

        headers = {
            "Authorization": f"Bearer {self.settings.MERCADO_PAGO_ACCESS_TOKEN}",
        }
        resp = await self.http_client.get(
            f"{self.BASE_URL}/v1/payments/search",
            params={"external_reference": codigo_pagamento},
            headers=headers,
        )
        resp.raise_for_status()
        resultados = resp.json().get("results", [])

        if not resultados:
            return StatusPagamentoMP(
                aprovado=False,
                status_detalhe="Pagamento ainda não identificado no Mercado Pago.",
            )

        ultimo_pgto = resultados[0]
        status = ultimo_pgto.get("status", "pending")
        payer_email = ultimo_pgto.get("payer", {}).get("email")

        return StatusPagamentoMP(
            aprovado=(status == "approved"),
            status_detalhe=status,
            email_pagador=payer_email,
        )

    def validar_assinatura_webhook(
    self,
    x_signature: Optional[str],
    x_request_id: Optional[str],
    data_id_query: Optional[str],
) -> bool:
        """
        Valida a autenticidade do webhook usando HMAC-SHA256 sobre o manifest:
        id:[data.id];request-id:[x-request-id];ts:[ts];
        """
        secret = self.settings.MERCADO_PAGO_WEBHOOK_SECRET
        if not secret or not x_signature:
            return False

        partes: dict[str, str] = {}
        for item in x_signature.split(","):
            if "=" in item:
                chave, valor = item.split("=", 1)
                partes[chave.strip()] = valor.strip()

        ts = partes.get("ts")
        v1 = partes.get("v1")
        if not ts or not v1:
            return False

        campos: list[str] = []
        if data_id_query:
            campos.append(f"id:{data_id_query.lower()};")
        if x_request_id:
            campos.append(f"request-id:{x_request_id};")
        campos.append(f"ts:{ts};")
        manifest = "".join(campos)

        esperada = hmac.new(
            secret.encode("utf-8"),
            manifest.encode("utf-8"),
            hashlib.sha256,
        ).hexdigest()

        return hmac.compare_digest(
            esperada.encode("utf-8"),
            v1.lower().encode("utf-8"),
        )

    async def consultar_pagamento_por_id(
        self, payment_id: str, simular_falha: bool = False
    ) -> StatusPagamentoMP:
        """
        Consulta um pagamento diretamente pelo ID numérico enviado no webhook
        (`data.id`), retornando também o `external_reference` (`VIP-...`).
        """
        if self.settings.is_mp_mock_mode:
            if simular_falha:
                return StatusPagamentoMP(
                    aprovado=False,
                    status_detalhe="rejected (Simulação)",
                    external_reference=payment_id,
                )
            return StatusPagamentoMP(
                aprovado=True,
                status_detalhe="approved",
                email_pagador=f"cliente_{payment_id}@exemplo.com",
                external_reference=payment_id,
            )

        headers = {
            "Authorization": f"Bearer {self.settings.MERCADO_PAGO_ACCESS_TOKEN}",
        }
        payment_id_safe = quote(str(payment_id), safe="")
        resp = await self.http_client.get(
            f"{self.BASE_URL}/v1/payments/{payment_id_safe}",
            headers=headers,
        )
        resp.raise_for_status()
        dados = resp.json()

        status = dados.get("status", "pending")
        return StatusPagamentoMP(
            aprovado=(status == "approved"),
            status_detalhe=status,
            email_pagador=(dados.get("payer") or {}).get("email"),
            external_reference=dados.get("external_reference"),
        )
