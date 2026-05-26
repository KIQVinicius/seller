# Bot de Prospecção Power BI — WhatsApp

Bot de qualificação de leads via WhatsApp para consultoria de Power BI conectado a ERPs.  
Fluxo: Meta Ads → WhatsApp → qualificação automatizada → agendamento de diagnóstico gratuito.

---

## Arquitetura

```
Lead (WhatsApp)
    │
    ▼
Z-API (webhook POST)
    │
    ▼
FastAPI /webhook/whatsapp
    │  ├─ Filtra fromMe / non-text
    │  ├─ Buffer 10s (agrupa rajadas)
    │  └─ Rate limit 3s/número
    │
    ▼
CrewAI Orchestrator
    │  ├─ Triador (gpt-4o) → decide agente + estado
    │  └─ Agente selecionado (gpt-4o-mini) → gera resposta
    │
    ├─→ SQLite (histórico + estado)
    ├─→ Z-API (envia resposta)
    └─→ Telegram (notifica lead quente / humano / erro)
```

### Estados da conversa

| Estado | Significado |
|---|---|
| INICIANDO | Primeira mensagem |
| QUALIFICANDO | Coletando dados do lead |
| TECNICO | Lead técnico (dúvida técnica específica) |
| PRONTO | Lead qualificado como QUENTE → agendamento |
| FRIO | Lead fora do perfil → sem resposta |
| HUMANO | Situação que exige atendimento manual |

---

## Pré-requisitos

- Python 3.11+
- Conta [Z-API](https://z-api.io) com instância ativa
- Chave [OpenAI](https://platform.openai.com)
- Bot Telegram (opcional, mas recomendado)
- [ngrok](https://ngrok.com) para expor o webhook local

---

## Setup

### 1. Clone e instale dependências

```bash
git clone <repo>
cd bot-prospec
python -m venv venv
# Windows:
venv\Scripts\activate
# Linux/Mac:
source venv/bin/activate

pip install -r requirements.txt
```

### 2. Configure variáveis de ambiente

```bash
cp .env.example .env
# Edite .env com suas chaves
```

Variáveis necessárias:

| Variável | Descrição |
|---|---|
| `OPENAI_API_KEY` | Chave da OpenAI |
| `ZAPI_INSTANCE_ID` | ID da instância Z-API |
| `ZAPI_INSTANCE_TOKEN` | Token da instância Z-API |
| `ZAPI_CLIENT_TOKEN` | Client-Token do Z-API (header de segurança) |
| `TELEGRAM_BOT_TOKEN` | Token do bot Telegram |
| `TELEGRAM_CHAT_ID` | ID do seu chat/canal no Telegram |
| `CALENDLY_URL` | Link do Cal.com para agendamento |
| `ENGINEER_PROFILE` | Seu perfil profissional (usado nos prompts) |
| `BUSINESS_HOURS_START` | Hora de início do atendimento (padrão: 8) |
| `BUSINESS_HOURS_END` | Hora de fim do atendimento (padrão: 20) |

### 3. Criar Bot Telegram (para notificações)

1. Fale com [@BotFather](https://t.me/BotFather) no Telegram
2. `/newbot` → siga as instruções → copie o token
3. Inicie uma conversa com o bot que você criou
4. Acesse: `https://api.telegram.org/bot<TOKEN>/getUpdates`
5. Copie o `chat_id` do resultado

### 4. Configurar instância Z-API

1. Acesse [z-api.io](https://z-api.io) e crie uma conta
2. Crie uma instância → escaneie o QR code com seu WhatsApp
3. Copie Instance ID, Instance Token e Client Token para o `.env`
4. Em **Webhooks**, configure a URL de recebimento (passo 6 abaixo)

---

## Rodando localmente

### Iniciar o servidor

```bash
uvicorn main:app --reload --port 8000
```

### Expor para internet com ngrok

```bash
ngrok http 8000
```

Copie a URL HTTPS gerada (ex: `https://abc123.ngrok.io`) e configure no painel Z-API:

- **Webhook de recebimento**: `https://abc123.ngrok.io/webhook/whatsapp`

---

## Testando sem WhatsApp real

Use o endpoint `/webhook/test` para simular conversas:

```bash
# Primeira mensagem
curl -X POST http://localhost:8000/webhook/test \
  -H "Content-Type: application/json" \
  -d '{"phone": "5511999999999", "text": "Oi, vi o anúncio de vocês"}'

# Aguarde ~12 segundos e veja os logs para a resposta

# Segunda mensagem
curl -X POST http://localhost:8000/webhook/test \
  -H "Content-Type: application/json" \
  -d '{"phone": "5511999999999", "text": "Tenho uma distribuidora de alimentos, faturamos uns 15 milhões por ano"}'
```

Ou use o script de simulação:

```bash
python simulate.py
```

---

## Rodando testes unitários

```bash
python -m pytest tests/ -v
```

Os testes usam stubs — não consomem créditos da OpenAI.

---

## Deploy

### Railway (recomendado)

```bash
# Instale Railway CLI
npm install -g @railway/cli

railway login
railway init
railway up
```

Configure as variáveis de ambiente no painel Railway e adicione o `Procfile`:

```
web: uvicorn main:app --host 0.0.0.0 --port $PORT
```

### Render

1. Conecte seu repositório no [render.com](https://render.com)
2. Build command: `pip install -r requirements.txt`
3. Start command: `uvicorn main:app --host 0.0.0.0 --port $PORT`
4. Configure as env vars no painel

---

## Ajustando prompts dos agentes

Todos os prompts estão em [`crew/agents.py`](crew/agents.py).  
Cada agente tem `role`, `goal` e `backstory` — edite o `backstory` para refinar o comportamento.

Exemplo — mudar a sequência de perguntas do qualificador:
```python
# crew/agents.py → qualificador_agent()
# Edite o campo "Sequência de perguntas" no backstory
```

As decisões do triador ficam logadas em `logs/triage.jsonl` — use para identificar onde o bot erra.

---

## Adicionando novos estados/agentes

1. **Novo agente**: adicione uma função em `crew/agents.py` seguindo o padrão existente
2. **Novo estado**: adicione o nome em `crew/tasks.py` → `STATES` list e no prompt do triador
3. **Roteamento**: atualize `AGENT_MAP` em `crew/orchestrator.py`
4. **Lógica pós-estado**: adicione tratamento em `main.py` → `process_message()`

---

## Estrutura de arquivos

```
.
├── main.py                   # FastAPI + webhook + lógica de fluxo
├── crew/
│   ├── agents.py             # Definição dos 5 agentes (prompts aqui)
│   ├── tasks.py              # Templates de tarefas
│   └── orchestrator.py       # Lógica de execução da crew
├── integrations/
│   ├── zapi.py               # Cliente HTTP da Z-API
│   └── notifier.py           # Notificações Telegram
├── storage/
│   ├── models.py             # Schema SQLAlchemy
│   └── conversations.py      # CRUD de conversas e mensagens
├── tests/
│   └── test_orchestrator.py  # Testes unitários com mocks
├── logs/
│   └── triage.jsonl          # Log estruturado das decisões do triador
└── simulate.py               # Script de simulação local
```
