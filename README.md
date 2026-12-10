# 🤖 VIPBot — Automação de Assinaturas VIP no Telegram

![Python](https://img.shields.io/badge/Python-3.11%2B-3776AB?logo=python&logoColor=white)
![FastAPI](https://img.shields.io/badge/FastAPI-009688?logo=fastapi&logoColor=white)
![aiogram](https://img.shields.io/badge/aiogram-v3-2CA5E0?logo=telegram&logoColor=white)
![PostgreSQL](https://img.shields.io/badge/PostgreSQL-4169E1?logo=postgresql&logoColor=white)
![Redis](https://img.shields.io/badge/Redis-DC382D?logo=redis&logoColor=white)
![Docker](https://img.shields.io/badge/Docker-2496ED?logo=docker&logoColor=white)

Bot assíncrono para **venda, gestão e controle de acesso** de assinaturas em grupos VIP do Telegram, com integração ao **Mercado Pago (Checkout Pro)**, persistência transacional em **PostgreSQL** e cache/idempotência em **Redis**.

---

## 📑 Sumário

- [Funcionalidades](#-funcionalidades)
- [Stack Tecnológica](#️-stack-tecnológica)
- [Arquitetura](#️-arquitetura)
- [Destaques Técnicos](#-destaques-técnicos)
- [Modelagem do Banco de Dados](#️-modelagem-do-banco-de-dados)
- [Fluxos do Sistema](#-fluxos-do-sistema)
- [Comandos Administrativos](#-comandos-administrativos)
- [Pré-requisitos](#-pré-requisitos)
- [Instalação e Execução Local](#-instalação-e-execução-local)
- [Variáveis de Ambiente](#️-variáveis-de-ambiente)
- [Endpoints da API](#-endpoints-da-api)
- [Deploy](#-deploy)
- [Contribuindo](#-contribuindo)
- [Licença](#-licença)

---

## ✨ Funcionalidades

- 🛒 Vitrine de planos com checkout via **Mercado Pago (Checkout Pro)**
- 🔐 Liberação automática de acesso com **link de convite único** (uso único, válido por 24h)
- 🔁 **Renovação antecipada**: compra agendada quando o cliente já possui assinatura ativa
- 🛡️ **Antifraude**: bloqueio de reuso de código de pagamento e de e-mails vinculados a contas banidas
- 👮 Painel administrativo via comandos no próprio Telegram
- 📊 Métricas diárias de vendas, renovações e contas ativas
- 🧪 **Modo Simulador** do Mercado Pago para desenvolvimento e testes
- ♻️ Idempotência de updates do Telegram e cache de catálogo com Redis

---

## 🛠️ Stack Tecnológica

| Camada | Tecnologia |
|---|---|
| **Linguagem** | Python 3.11+ (`asyncio`) |
| **Web & Webhooks** | FastAPI + Uvicorn |
| **Bot** | aiogram v3 (`ParseMode.HTML`, `Router`, `FSMContext` com `RedisStorage`) |
| **Banco de Dados** | PostgreSQL com `psycopg3` e pool assíncrono (`AsyncConnectionPool` + `dict_row`) |
| **Cache & Estado** | Redis (`redis.asyncio`) |
| **Cliente HTTP** | `httpx.AsyncClient` compartilhado no ciclo de vida da aplicação |
| **Validação & Config** | Pydantic v2 e `pydantic-settings` |
| **Infra local** | Docker Compose |

---

## 🏗️ Arquitetura

O projeto segue uma **arquitetura em camadas (N-Layered Architecture)**, isolando regras de negócio, acesso a dados, integrações externas e interface do Telegram.

```text
vipbot/
├── app/
│   ├── bot/                        # Camada de Apresentação (Telegram / aiogram v3)
│   │   ├── handlers/
│   │   │   ├── admin.py            # Fluxo e comandos restritos aos administradores
│   │   │   └── cliente.py          # Jornada de compra e renovação do assinante
│   │   ├── keyboards/
│   │   │   ├── admin_kb.py         # Teclados inline e callbacks administrativos
│   │   │   └── cliente_kb.py       # Teclados inline tipados (CallbackData) do cliente
│   │   ├── filters.py              # Filtro de permissão (IsAdminFilter)
│   │   ├── loader.py               # Configuração do Bot, Dispatcher, Storage e Middlewares
│   │   └── middlewares.py          # Idempotência (Redis) e Injeção de Dependências
│   ├── core/
│   │   └── config.py               # Carregamento e validação das variáveis de ambiente
│   ├── domain/
│   │   ├── exceptions.py           # Exceções semânticas de regra de negócio
│   │   └── models.py               # Modelos Pydantic trafegados entre as camadas
│   ├── infrastructure/
│   │   ├── database.py             # Pool de conexões assíncronas do PostgreSQL
│   │   └── redis_client.py         # Cliente Redis e trava de deduplicação por update_id
│   ├── integrations/
│   │   └── mercadopago.py          # Comunicação HTTP com Mercado Pago + Modo Simulador
│   ├── repositories/               # Camada de Persistência (queries SQL puras)
│   │   ├── admin_repo.py
│   │   ├── cliente_repo.py
│   │   ├── plano_repo.py
│   │   ├── transacao_repo.py
│   │   └── vendas_repo.py
│   ├── services/                   # Camada de Negócio e Orquestração
│   │   ├── admin_service.py
│   │   ├── assinatura_service.py
│   │   └── catalogo_service.py
│   ├── init_db.py                  # Script idempotente de criação de tabelas (DDL) e seed
│   └── main.py                     # Entrypoint FastAPI, Lifespan, Webhooks e Healthcheck
├── docker-compose.yml              # Serviços locais de PostgreSQL e Redis
├── requirements.txt                # Dependências do projeto
└── .env                            # Variáveis de ambiente (não versionado)
```

---

## 🎯 Destaques Técnicos

- **Idempotência de Updates:** o `IdempotencyMiddleware` registra cada `update_id` no Redis (`SET ... NX` com TTL de 24h), descartando reenvios duplicados do Telegram antes mesmo de abrir conexão com o banco.
- **Connection-per-Update:** o `DependencyInjectionMiddleware` empresta uma conexão do `AsyncConnectionPool` durante a execução de cada evento e injeta `conn`, `redis` e os serviços diretamente nos handlers e filtros.
- **Consistência ACID:** a confirmação de pagamento atualiza `transacoes`, `clientes` e `vendas` dentro de um único bloco atômico (`async with conn.transaction():`).
- **Cache-Aside no Catálogo:** o `CatalogoService` armazena os planos ativos no Redis por 5 minutos (TTL = 300s), reduzindo consultas ao PostgreSQL a cada `/start`.

---

## 🗄️ Modelagem do Banco de Dados

O PostgreSQL é estruturado em **5 tabelas principais**, criadas via `app/init_db.py`:

| Tabela | Finalidade |
|---|---|
| `planos` | Catálogo de assinaturas (`nome`, `duracao_dias`, `valor`, `descricao`, `ativo`). |
| `clientes` | Leads e assinantes (`id_telegram`, `nome`, `plano_id`, `data_vencimento`, `proximo_plano_id`, `status`: `ativo`, `vencido` ou `banido`). |
| `admins` | Lista de `id_telegram` autorizados a executar comandos administrativos. |
| `transacoes` | Histórico financeiro e antifraude (`codigo`, `email`, `id_telegram`, `plano_id`, `valor`, `status`: `pendente`, `aprovado`, `recusado` ou `resgatado`). |
| `vendas` | Métricas diárias consolidadas (`vendas_hoje`, `vendas_ontem`, `contas_ativas`, `qtd_plano_mensal`, `qtd_plano_semestral`, `qtd_plano_anual`, `qtd_renovacoes`). |

---

## 🔄 Fluxos do Sistema

### Jornada do Cliente (6 etapas)

1. **Entrada (`/start`):** verifica se o usuário está banido; caso contrário, cadastra ou atualiza o lead na tabela `clientes` com status inicial `vencido`.
2. **Vitrine de Planos:** exibe saudação personalizada e lista os planos ativos (via cache Redis) com botões inline.
3. **Checkout:** ao escolher um plano, gera uma preferência no Mercado Pago com referência única (`VIP-{id_telegram}-{uuid}`) e registra a transação como `pendente`.
4. **Pagamento & Navegação:** exibe resumo do pedido, link externo de pagamento, botão de confirmação e botão **Voltar** para trocar de plano sem poluir o chat.
5. **Validação & Antifraude:** consulta o gateway, impede resgate duplicado do mesmo código e bloqueia e-mails associados a contas previamente banidas. Se o cliente já tem assinatura ativa, a compra é agendada em `proximo_plano_id` (renovação antecipada).
6. **Liberação VIP:** desbane o usuário (se houver remoção anterior) e gera um link de convite exclusivo (`member_limit=1`, válido por 24 horas) para o Grupo VIP.

```mermaid
flowchart LR
    A[/start/] --> B[Vitrine de Planos]
    B --> C[Checkout<br/>Mercado Pago]
    C --> D[Pagamento]
    D --> E{Validação<br/>e Antifraude}
    E -- Aprovado --> F[Link VIP<br/>uso único]
    E -- Recusado --> B
```

---

## 👮 Comandos Administrativos

Protegidos pelo `IsAdminFilter` (validação na tabela `admins`):

| Comando | Descrição |
|---|---|
| `/ativo` | Contabiliza quantos clientes estão com `status = 'ativo'`. |
| `/expirados` | Contabiliza quantos clientes estão com `status = 'vencido'`. |
| `/assinante <id_telegram>` | Exibe a ficha completa do cliente com `JOIN` na tabela `planos` (plano atual e agendado). |
| `/banir <id_telegram>` | Altera o status do cliente para `banido` no banco e o remove do Grupo VIP. |
| `/vendas_hoje` | Exibe o total de vendas do dia detalhado por plano e quantidade de renovações. |
| `/vendas_ontem` | Exibe o total consolidado de vendas registradas no dia anterior. |
| `/criar_plano` | Inicia fluxo guiado (FSM, com botão **Cancelar**) para cadastrar um plano (`nome`, `duracao_dias`, `valor`, `descricao`) e invalida o cache. |
| `/status_plano` | Inicia fluxo guiado (FSM, com botão **Cancelar**) para alternar o status `ativo` (`True`/`False`) de um plano pelo ID. |
| `/msg_vencidos <texto>` | Envia uma mensagem direta em massa para todos os clientes com `status = 'vencido'`. |

---

## 📋 Pré-requisitos

- [Python 3.11+](https://www.python.org/downloads/)
- [Docker](https://docs.docker.com/get-docker/) e Docker Compose
- Um bot criado no [@BotFather](https://t.me/BotFather) (token)
- Um grupo VIP no Telegram com o bot como administrador (permissão para banir e convidar usuários)
- Conta no [Mercado Pago Developers](https://www.mercadopago.com.br/developers) (opcional em desenvolvimento, graças ao Modo Simulador)

---

## 🚀 Instalação e Execução Local

**1. Clone o repositório**

```bash
git clone https://github.com/seu-usuario/vipbot.git
cd vipbot
```

**2. Suba o PostgreSQL e o Redis via Docker Compose**

```bash
docker compose up -d
```

**3. Crie e ative o ambiente virtual**

```bash
python -m venv .venv

# Windows (PowerShell)
.venv\Scripts\Activate.ps1

# Linux/macOS
source .venv/bin/activate
```

**4. Instale as dependências**

```bash
pip install -r requirements.txt
```

**5. Configure as variáveis de ambiente**

Crie o arquivo `.env` na raiz do projeto (veja a [próxima seção](#️-variáveis-de-ambiente)).

**6. Inicialize as tabelas e os planos padrão**

```bash
python -m app.init_db
```

**7. Cadastre seu usuário como administrador**

```sql
INSERT INTO admins (nome, id_telegram)
VALUES ('Seu Nome', 123456789);
```

**8. Inicie a aplicação**

```bash
uvicorn app.main:app --reload
```

> Em `ENVIRONMENT=development`, o bot remove qualquer webhook ativo e inicia automaticamente em modo **Long Polling**.

---

## ⚙️ Variáveis de Ambiente

Crie um arquivo `.env` na raiz do projeto com base em `app/core/config.py`:

```env
# Ambiente: "development" (Polling) ou "production" (Webhook)
ENVIRONMENT=development

# Telegram
BOT_TOKEN=seu_token_do_botfather
WEBHOOK_URL=https://seu-dominio.up.railway.app/webhook/telegram
WEBHOOK_SECRET=segredo_webhook_telegram
VIP_GROUP_ID=-1001234567890

# Infraestrutura
DATABASE_URL=postgresql://usuario:senha@localhost:5432/vipbot
REDIS_URL=redis://localhost:6379/0

# Mercado Pago (tokens iniciados com "TEST-EXEMPLO" ativam o modo simulador)
MERCADO_PAGO_ACCESS_TOKEN=TEST-EXEMPLO-TOKEN-MERCADO-PAGO
MERCADO_PAGO_WEBHOOK_SECRET=segredo_mp
```

| Variável | Descrição |
|---|---|
| `ENVIRONMENT` | `development` (Long Polling) ou `production` (Webhook). |
| `BOT_TOKEN` | Token do bot gerado no BotFather. |
| `WEBHOOK_URL` | URL pública do endpoint de webhook do Telegram (produção). |
| `WEBHOOK_SECRET` | Segredo validado no header `X-Telegram-Bot-Api-Secret-Token`. |
| `VIP_GROUP_ID` | ID do grupo VIP (formato `-100...`). |
| `DATABASE_URL` | String de conexão do PostgreSQL. |
| `REDIS_URL` | String de conexão do Redis. |
| `MERCADO_PAGO_ACCESS_TOKEN` | Access token do Mercado Pago. Prefixo `TEST-EXEMPLO` ativa o **Modo Simulador**. |
| `MERCADO_PAGO_WEBHOOK_SECRET` | Segredo para validação das notificações do Mercado Pago. |

> ⚠️ **Nunca versione o arquivo `.env`.** Garanta que ele esteja listado no `.gitignore`.

---

## 🌐 Endpoints da API

| Método | Rota | Descrição |
|---|---|---|
| `POST` | `/webhook/telegram` | Recebe updates do Telegram em produção, validando o header `X-Telegram-Bot-Api-Secret-Token`. |
| `POST` | `/webhook/mercadopago` | Endpoint preparado para receber notificações IPN/Webhook do Mercado Pago. |
| `GET` | `/health` | Verifica a conectividade com PostgreSQL (`SELECT 1`) e Redis (`PING`) para monitoramento em nuvem (ex.: Railway). |

---

## ☁️ Deploy

O projeto está preparado para deploy em plataformas como o **Railway**:

1. Defina `ENVIRONMENT=production` e configure todas as variáveis de ambiente.
2. Provisione instâncias de PostgreSQL e Redis e informe `DATABASE_URL` e `REDIS_URL`.
3. Configure `WEBHOOK_URL` com o domínio público da aplicação.
4. Use `GET /health` como healthcheck.
5. Execute `python -m app.init_db` uma vez para criar as tabelas.
6. Comando de inicialização:

```bash
uvicorn app.main:app --host 0.0.0.0 --port $PORT
```

---

## 🤝 Contribuindo

Contribuições são bem-vindas!

1. Faça um fork do projeto
2. Crie uma branch: `git checkout -b feature/minha-feature`
3. Commit suas alterações: `git commit -m "feat: minha nova feature"`
4. Envie para o repositório: `git push origin feature/minha-feature`
5. Abra um Pull Request

---

## 📄 Licença

Distribuído sob a licença **MIT**. Consulte o arquivo `LICENSE` para mais informações.