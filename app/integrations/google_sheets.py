"""
Camada de Integração: Comunicação assíncrona com Google Sheets API via
gspread-asyncio 3.x (usa ClientManager) e Service Account.
"""

import json
import logging
from typing import Any
import gspread_asyncio
from google.oauth2.service_account import Credentials
from gspread.exceptions import WorksheetNotFound
from gspread.utils import ValueInputOption
from app.core.config import Settings

logger = logging.getLogger(__name__)

SCOPES = [
    "https://www.googleapis.com/auth/spreadsheets",
    "https://www.googleapis.com/auth/drive",
]


class GoogleSheetsClient:
    def __init__(self, settings: Settings) -> None:
        self.settings = settings
        self._client_manager: gspread_asyncio.ClientManager | None = None

        if settings.is_sheets_enabled:
            self._client_manager = gspread_asyncio.ClientManager(self._carregar_credenciais)

    @property
    def habilitado(self) -> bool:
        return self._client_manager is not None

    def _carregar_credenciais(self) -> Credentials:
        creds_json = self.settings.GOOGLE_SHEETS_CREDENTIALS_JSON.strip()
        if creds_json:
            info = json.loads(creds_json)
            return Credentials.from_service_account_info(info, scopes=SCOPES)

        return Credentials.from_service_account_file(
            self.settings.GOOGLE_SHEETS_CREDENTIALS_PATH.strip(),
            scopes=SCOPES,
        )

    async def _obter_aba(
        self, nome_aba: str, linhas_iniciais: int = 1000, cols_iniciais: int = 30
    ) -> gspread_asyncio.Worksheet:
        if not self._client_manager:
            raise RuntimeError("GoogleSheetsClient não está configurado.")

        client = await self._client_manager.authorize()
        spreadsheet = await client.open_by_key(self.settings.GOOGLE_SHEETS_SPREADSHEET_ID)
        try:
            return await spreadsheet.worksheet(nome_aba)
        except WorksheetNotFound:
            logger.info("Criando aba ausente '%s' na planilha.", nome_aba)
            return await spreadsheet.add_worksheet(
                title=nome_aba,
                rows=linhas_iniciais,
                cols=cols_iniciais,
            )

    async def substituir_aba(self, nome_aba: str, linhas: list[list[Any]]) -> None:
        """Limpa e reescreve a aba inteira em lote (ideal para abas consolidadas)."""
        ws = await self._obter_aba(nome_aba)
        await ws.clear()
        if linhas:
            await ws.update(
                range_name="A1",
                values=linhas,
                value_input_option=ValueInputOption.user_entered,
            )

    async def upsert_transacoes(
        self,
        nome_aba: str,
        cabecalho: list[str],
        linhas_alteradas: list[list[Any]],
        forcar_completo: bool = False,
    ) -> None:
        """
        Atualiza transações existentes pelo ID (coluna A) e anexa novas no final
        sem reescrever todo o histórico. Se a aba estiver vazia ou forçar completo,
        reescreve cabeçalho + todas as linhas recebidas.
        """
        ws = await self._obter_aba(nome_aba)

        if forcar_completo:
            await ws.clear()
            conteudo = [cabecalho, *linhas_alteradas]
            await ws.update(
                range_name="A1",
                values=conteudo,
                value_input_option=ValueInputOption.user_entered,
            )
            return

        coluna_ids = await ws.col_values(1)
        if not coluna_ids:
            await ws.update(
                range_name="A1",
                values=[cabecalho, *linhas_alteradas],
                value_input_option=ValueInputOption.user_entered,
            )
            return

        mapa_id_linha: dict[int, int] = {}
        for numero_linha, valor_celula in enumerate(coluna_ids[1:], start=2):
            texto = str(valor_celula).strip()
            if texto.isdigit():
                mapa_id_linha[int(texto)] = numero_linha

        updates: list[dict[str, Any]] = []
        novas_linhas: list[list[Any]] = []

        for linha in linhas_alteradas:
            tx_id = int(linha[0])
            if tx_id in mapa_id_linha:
                row_num = mapa_id_linha[tx_id]
                updates.append({"range": f"A{row_num}", "values": [linha]})
            else:
                novas_linhas.append(linha)

        if updates:
            await ws.batch_update(
                updates,
                value_input_option=ValueInputOption.user_entered,
            )
        if novas_linhas:
            await ws.append_rows(
                values=novas_linhas,
                value_input_option=ValueInputOption.user_entered,
            )